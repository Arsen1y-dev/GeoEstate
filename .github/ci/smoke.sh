#!/usr/bin/env bash
set -euo pipefail

tmp=$(mktemp -d)
pid=
cleanup() {
  if [[ -n "$pid" ]]; then
    kill "$pid" 2>/dev/null || true
    wait "$pid" 2>/dev/null || true
  fi
  rm -rf "$tmp"
}
trap cleanup EXIT

# Bind before reporting the OS-assigned port, avoiding a shared fixed port.
PORT_FILE="$tmp/port" python3 - <<'PY' >"$tmp/http.log" 2>&1 &
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path

handler = partial(SimpleHTTPRequestHandler, directory=Path("web/dist").resolve())
with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
    Path(os.environ["PORT_FILE"]).write_text(str(server.server_port), encoding="ascii")
    server.serve_forever()
PY
pid=$!
for _ in {1..100}; do
  [[ -s "$tmp/port" ]] && break
  kill -0 "$pid"
  sleep 0.1
done
if [[ ! -s "$tmp/port" ]]; then cat "$tmp/http.log"; exit 1; fi

export CI=1 REAL_LOCAL=0 BROWSER_ENGINE=chromium
export GEOESTATE_HTTP="http://127.0.0.1:$(cat "$tmp/port")/"
export PLAYWRIGHT_MODULE="$PWD/.github/ci/browser/node_modules/playwright"
node web/scripts/city-location-regression.cjs
node web/scripts/valuation-intent-validation.cjs
node web/scripts/favorite-review-validation.cjs

node web/scripts/engels-market-validation.cjs

node web/scripts/versioned-radar-validation.cjs "$PWD/web/dist"

node web/scripts/backup-transfer-validation.cjs "$PWD/web/dist"
# Restore the geography legend and analytics reader acceptance on every build.
node web/scripts/market-map-interaction-validation.cjs
node web/scripts/market-reader-validation.cjs
MARKET_READER_SCENARIO=live node web/scripts/market-reader-validation.cjs
