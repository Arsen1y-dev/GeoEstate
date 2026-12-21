#!/bin/bash
# Explicit one-time label extraction only after a fully qualified final receipt.
# Never schedule or call for daily collection; this command opens asking prices.
set -euo pipefail
umask 077
ROOT="$(cd "$(dirname "${1:?private frozen directory required}")" && pwd)/$(basename "$1")"
PLAN="${2:?qualified private label plan required}"
LABELS="${3:?new private label output required}"
PY="${GE_PROSPECTIVE_PYTHON:-$HOME/Desktop/Диплом/.venv_ml/bin/python}"
SSH=(ssh -B en0 -i "$HOME/.ssh/geoestate_elenahost_ed25519" -o BatchMode=yes -o IdentitiesOnly=yes -o StrictHostKeyChecking=yes -o ConnectTimeout=8 root@95.170.96.134)
[ ! -e "$LABELS" ]
CITY="$("$PY" -B - "$ROOT" "$PLAN" <<'PY'
import hashlib,json,pathlib,sys
from datetime import datetime,timezone,timedelta
r=pathlib.Path(sys.argv[1]);p=json.loads(pathlib.Path(sys.argv[2]).read_text());m=json.loads((r/'manifest.json').read_text())
freeze=json.loads((r/'FREEZE.json').read_text())
runner=json.loads((r/'RUNNER.json').read_text())
for name,expected in runner['sha256'].items():
    if hashlib.sha256((r/name).read_bytes()).hexdigest()!=expected:raise SystemExit('Frozen runner changed: '+name)

for name,expected in freeze['sha256'].items():
    if hashlib.sha256((r/name).read_bytes()).hexdigest()!=expected:raise SystemExit('Frozen artifact changed: '+name)
if (datetime.now(timezone.utc)<datetime.fromisoformat(m['end_exclusive'])+timedelta(days=1)
    or p.get('purpose')!='private_research' or p.get('qualified') is not True or p.get('release_qualified') is not False
    or p.get('city')!=m['city'] or p.get('manifest_sha256')!=freeze['sha256']['manifest.json']
    or m['city'] not in {'moscow','saratov'}):
    raise SystemExit('Qualified finished regional research plan required')
print(m['city'])
PY
)"
PART="$(mktemp "${LABELS}.partial.XXXXXX")"
trap 'rm -f -- "$PART"' EXIT
CODE="$ROOT/code/prospective_cohort_extract.py"
N="$(wc -c < "$CODE" | tr -d ' ')"
cat "$CODE" "$PLAN" | "${SSH[@]}" "docker exec -i geoestate-ml-service timeout 180s nice -n 19 python -B -c 'import sys; exec(compile(sys.stdin.buffer.read(int(sys.argv.pop(1))),\"prospective-extractor\",\"exec\"))' $N --mode labels --city $CITY --data-root /app/data" > "$PART"
[ ! -e "$LABELS" ] && mv "$PART" "$LABELS"
echo 'Original prices secured for one-use scoring; no retuning on this cohort.'
