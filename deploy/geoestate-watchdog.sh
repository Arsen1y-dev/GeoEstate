#!/bin/bash
set -euo pipefail

state=/run/geoestate-watchdog
mkdir -p "$state"
now=$(date +%s)

healthy() {
    rm -f -- "$state/$1.failed"
}

recover_if_persistent() {
    local name=$1 first_failure last_recovery=0
    shift
    if [[ ! -f "$state/$name.failed" ]]; then
        printf '%s\n' "$now" >"$state/$name.failed"
        echo "$name: first failed check"
        return 0
    fi
    read -r first_failure <"$state/$name.failed"
    if [[ -f "$state/$name.retry" ]]; then
        read -r last_recovery <"$state/$name.retry"
    fi
    if (( now - first_failure < 45 || now - last_recovery < 300 )); then
        return 0
    fi
    printf '%s\n' "$now" >"$state/$name.retry"
    echo "$name: recovering after repeated failed checks"
    if ! "$@"; then
        echo "$name: recovery command failed"
    fi
}

for name in geoestate-clickhouse geoestate-ml-service geoestate-airflow; do
    status=$(timeout 8s docker inspect --format '{{.State.Status}} {{.State.Health.Status}}' "$name" 2>/dev/null) || continue
    if [[ "$status" == "running unhealthy" ]]; then
        recover_if_persistent "$name" timeout 85s docker restart -t 25 "$name"
    else
        healthy "$name"
    fi
done

if ! systemctl is-active --quiet nginx; then
    recover_if_persistent nginx timeout 25s systemctl start nginx
elif curl -fsS --noproxy '*' --max-time 4 http://127.0.0.1:8000/health >/dev/null; then
    if curl -fsS --noproxy '*' --max-time 4 http://127.0.0.1/health >/dev/null; then
        healthy nginx
    else
        recover_if_persistent nginx timeout 25s systemctl restart nginx
    fi
fi

# CAPTCHA pauses still write one run every fifteen minutes.
# A missing or stale report only counts after the worker has had time to run.
started=$(timeout 8s docker inspect --format '{{if .State.Running}}{{.State.StartedAt}}{{end}}' geoestate-monitoring 2>/dev/null) || exit 0
if [[ -n "$started" ]]; then
    active_since=$(date -d "$started" +%s)
    last_run=$(stat -c %Y /opt/geoestate/data/monitoring/runs.jsonl 2>/dev/null || echo 0)
    if (( now - active_since > 2100 && now - last_run > 2100 )); then
        recover_if_persistent geoestate-monitoring timeout 100s docker restart -t 65 geoestate-monitoring
    else
        healthy geoestate-monitoring
    fi
fi
