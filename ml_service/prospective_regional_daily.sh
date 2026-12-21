#!/bin/bash
# Private label-blind cumulative snapshot. Never invokes a collector or writes to VPS.
set -euo pipefail
umask 077
ROOT="$(cd "$(dirname "${1:?private frozen directory required}")" && pwd)/$(basename "$1")"
PY="${GE_PROSPECTIVE_PYTHON:-$HOME/Desktop/Диплом/.venv_ml/bin/python}"
SSH=(ssh -B en0 -i "$HOME/.ssh/geoestate_elenahost_ed25519" -o BatchMode=yes -o IdentitiesOnly=yes -o StrictHostKeyChecking=yes -o ConnectTimeout=8 root@95.170.96.134)
# Verify the pre-window artifact and exact extractor version; never rewrite them.
META="$("$PY" -B - "$ROOT" <<'PY'
import hashlib,json,pathlib,sys
from datetime import datetime,timezone,timedelta
r=pathlib.Path(sys.argv[1]);freeze=json.loads((r/'FREEZE.json').read_text());m=json.loads((r/'manifest.json').read_text())
if freeze.get('status')!='frozen_before_window' or m['city'] not in {'moscow','saratov'}:raise SystemExit('invalid regional freeze')
runner=json.loads((r/'RUNNER.json').read_text())
for name,expected in runner['sha256'].items():
    if hashlib.sha256((r/name).read_bytes()).hexdigest()!=expected:raise SystemExit('Frozen runner changed: '+name)

for name,expected in freeze['sha256'].items():
    p=r/name
    if hashlib.sha256(p.read_bytes()).hexdigest()!=expected:raise SystemExit('Frozen artifact changed: '+name)
now=datetime.now(timezone.utc)-timedelta(minutes=1)
start,end=datetime.fromisoformat(m['start']),datetime.fromisoformat(m['end_exclusive'])
if now<start:raise SystemExit('Future window has not started: no extraction')
if now>=end+timedelta(days=2):raise SystemExit('Scheduled window receipt closure passed; inspect existing final receipt')
print(m['city'],m['start'],m['end_exclusive'],m['scope_geometry_sha256'],now.isoformat(),now.strftime('%Y%m%dT%H%M%SZ'))
PY
)"
read -r CITY START END GEOSHA ASOF STAMP <<< "$META"
[ -n "$CITY" ] && [ -n "$STAMP" ]
mkdir -p "$ROOT/snapshots"
RAW="$ROOT/snapshots/$STAMP.raw.jsonl"
OUT="$ROOT/snapshots/$STAMP"
[ ! -e "$RAW" ] && [ ! -e "$OUT" ]
PART="$(mktemp "$ROOT/snapshots/$STAMP.partial.XXXXXX")"
trap 'rm -f -- "$PART"' EXIT
# Conservative capacity gate; only read. No upgrade or production restart.
"${SSH[@]}" 'set -eu; awk "/MemAvailable:/{if (\$2 < 4194304) exit 1; ok=1} END{if (!ok) exit 1}" /proc/meminfo; test "$(df -Pk / | awk "NR==2{print \$4}")" -gt 10485760; awk "/^some /{split(\$2,a,\"=\");exit !(a[2]<25)}" /proc/pressure/cpu; awk "/^some /{split(\$2,a,\"=\");exit !(a[2]<5)}" /proc/pressure/io' || { echo 'resource guard: no export' >&2; exit 1; }
"${SSH[@]}" "docker exec -i geoestate-ml-service timeout 180s nice -n 19 python -B - --mode snapshot --city $CITY --data-root /app/data --geometry /app/ml_service/api/district_boundaries/$CITY.geojson --geometry-sha256 $GEOSHA --start $START --end-exclusive $END --as-of $ASOF" < "$ROOT/code/prospective_cohort_extract.py" > "$PART"
mv "$PART" "$RAW"
PREVIOUS="$(find "$ROOT/snapshots" -mindepth 2 -maxdepth 2 -name receipt.json -print | sort | tail -1)"
ARGS=(--mode finalize --frozen "$ROOT" --snapshot "$RAW" --out "$OUT")
[ -z "$PREVIOUS" ] || ARGS+=(--previous-receipt "$PREVIOUS")
[ ! -f "$ROOT/source-policy.json" ] || ARGS+=(--source-policy "$ROOT/source-policy.json")
PYTHONDONTWRITEBYTECODE=1 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 NUMEXPR_NUM_THREADS=1 "$PY" -B "$ROOT/code/prospective_cohort_finalize.py" "${ARGS[@]}"
