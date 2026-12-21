#!/usr/bin/env bash
# Run only on VPS, after a reviewed candidate and current vhost digest are confirmed.
# No HTTP redirect, no database writes, no container restarts.
set -euo pipefail
umask 077
[[ $# == 2 && $2 =~ ^[0-9a-f]{64}$ && -f $1 && ! -L $1 ]] ||
    { echo "Usage: $0 <candidate-conf> <current-vhost-sha256>" >&2; exit 2; }
live=/etc/nginx/conf.d/geoestate-admin-tls.conf
[[ -f $live && ! -L $live ]] || exit 3
candidate=$(realpath -- "$1")
expected=$2
hash() { sha256sum -- "$1" | cut -d' ' -f1; }
[[ $(hash "$live") == "$expected" ]] || { echo "Vhost changed; stop" >&2; exit 3; }
release=$(mktemp -d /var/lib/geoestate-releases/public-https-XXXXXXXX)
cp -p -- "$live" "$release/before.conf"
[[ $(hash "$release/before.conf") == "$expected" ]] || exit 3
cp -- "$candidate" "$release/candidate.conf"
new=$(hash "$release/candidate.conf")
[[ $new != "$expected" ]] || { echo "No change; stop" >&2; exit 3; }
# A private staging name is outside conf.d's *.conf glob.
swap=$(mktemp /etc/nginx/conf.d/.geoestate-tls-XXXXXXXX)
cleanup() { rm -f -- "$swap"; }
trap cleanup EXIT
atomic() { install -m 0644 -o root -g root -- "$1" "$swap"; mv -fT -- "$swap" "$live"; }
rollback() {
    status=$?
    trap - ERR
    if [[ $(hash "$live") == "$new" ]]; then
        atomic "$release/before.conf"
        nginx -t && systemctl reload nginx
        [[ $(hash "$live") == "$expected" ]]
        echo "Restored previous vhost; backup: $release" >&2
    else
        echo "Vhost changed; refuse rollback, backup: $release" >&2
    fi
    exit "$status"
}
trap rollback ERR
[[ $(hash "$live") == "$expected" ]]
atomic "$release/candidate.conf"
nginx -t
systemctl reload nginx
# Trust the actual certificate (no -k); direct loopback while preserving IP origin/SNI.
curl_tls=(curl --noproxy '*' --connect-to 95.170.96.134:443:127.0.0.1:443 --max-time 10 -fsS)
curl_http=(curl --noproxy '*' --connect-to 95.170.96.134:80:127.0.0.1:80 --max-time 10 -fsS)
# nginx reload returns after sending the signal, before the new workers are
# necessarily accepting connections. Wait for the exact new public root, not
# merely for a response. A persistent 404 or mismatch still triggers rollback.
ready=0
for attempt in {1..10}; do
    if "${curl_tls[@]}" https://95.170.96.134/ > "$release/https-index" 2> "$release/readiness-error" &&
       [[ $(hash "$release/https-index") == "$(hash /var/www/geoestate/index.html)" ]]; then
        ready=1
        break
    fi
    sleep 1
done
[[ $ready == 1 ]]
"${curl_http[@]}" http://95.170.96.134/ > "$release/http-index"
[[ $(hash "$release/https-index") == "$(hash /var/www/geoestate/index.html)" ]]
[[ $(hash "$release/http-index") == "$(hash "$release/https-index")" ]]
"${curl_tls[@]}" https://95.170.96.134/health | grep -q healthy
"${curl_http[@]}" http://95.170.96.134/health | grep -q healthy
for url_code in 'https://95.170.96.134/admin/:303' 'https://95.170.96.134/admin/api/status:401' 'https://95.170.96.134/api/private:404' 'http://95.170.96.134/admin/api/status:404'; do
    url=${url_code%:*}; code=${url_code##*:}
    if [[ $url == https:* ]]; then opts=(--connect-to 95.170.96.134:443:127.0.0.1:443); else opts=(--connect-to 95.170.96.134:80:127.0.0.1:80); fi
    [[ $(curl --noproxy '*' "${opts[@]}" --max-time 10 -sS -o /dev/null -w '%{http_code}' "$url") == "$code" ]]
done
trap - ERR
printf 'Both origins, public health, private admin guard verified; backup: %s\n' "$release"
