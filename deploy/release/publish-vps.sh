#!/usr/bin/env bash
# Controlled frontend deployment of GitHub Actions' immutable release bundle.
# Usage: publish-vps.sh <bundle-directory> <expected-live-index-sha256>
set -euo pipefail
[[ $# == 2 && $2 =~ ^[0-9a-f]{64}$ ]] || { echo 'Usage: publish-vps.sh <bundle-directory> <expected-live-index-sha256>' >&2; exit 2; }
here=$(cd -- "$(dirname -- "$0")" && pwd)
repo=$(git -C "$here" rev-parse --show-toplevel)
bundle=$(cd -- "$1" && pwd); expected=$2
identity=${GEOESTATE_SSH_IDENTITY:-$HOME/.ssh/geoestate_elenahost_ed25519}
target=${GEOESTATE_SSH_TARGET:-root@95.170.96.134}
sshopts=(-o BatchMode=yes -o IdentitiesOnly=yes -o StrictHostKeyChecking=yes -o ConnectTimeout=8 -i "$identity")
if [[ -n ${GEOESTATE_SSH_INTERFACE:-} ]]; then sshopts+=(-B "$GEOESTATE_SSH_INTERFACE"); fi
# Use only the artifact produced by a successful controlled main release.
(cd "$bundle"; shasum -a 256 -c SHA256SUMS)
commit=$(sed -n 's/^commit=//p' "$bundle/BUILD.txt")
[[ "$commit" =~ ^[0-9a-f]{40}$ ]] || exit 3
git -C "$repo" merge-base --is-ancestor "$commit" origin/main
work=$(mktemp -d);trap 'rm -rf "$work"' EXIT
python3 - "$bundle/dist.tar.gz" "$work" <<'PY'
import sys,tarfile,pathlib
with tarfile.open(sys.argv[1]) as t:
 for m in t.getmembers():
  p=pathlib.PurePosixPath(m.name)
  if p.is_absolute() or '..' in p.parts or not p.parts or p.parts[0]!='dist' or not(m.isfile() or m.isdir()):raise ValueError('unsafe tar member')
 t.extractall(sys.argv[2],filter='data')
PY
# Revalidate the actual extracted location files against the exact release commit,
# not a mutable checkout. Missing old geometry-safe inputs also fail closed.
mkdir "$work/source"
git -C "$repo" archive "$commit" web/public/locations web/src/data/city-presets.json ml_service/api/district_boundaries | tar -xf - -C "$work/source"
python3 "$here/verify_locations.py" --boundaries "$work/source/ml_service/api/district_boundaries" --locations "$work/source/web/public/locations" --presets "$work/source/web/src/data/city-presets.json"
mv "$work/source/ml_service/api/district_boundaries" "$work/district_boundaries"
python3 "$here/verify_locations.py" --boundaries "$work/district_boundaries" --locations "$work/dist/locations" --identical-to "$work/source/web/public/locations"
cp "$here/verify_locations.py" "$here/publish_frontend.py" "$work/"
python3 "$work/publish_frontend.py" manifest --dist "$work/dist" --release "$work";printf '%s\n' "$commit" > "$work/COMMIT"
# bundle contains only public frontend output + manifest and guarded publisher.
(cd "$work"; COPYFILE_DISABLE=1 tar -czf upload.tgz dist SHA256SUMS.json publish_frontend.py verify_locations.py district_boundaries COMMIT; shasum -a 256 upload.tgz > upload.sha)
release="/var/lib/geoestate-releases/frontend-${commit:0:12}-$(date -u +%Y%m%dT%H%M%SZ)"
[[ "$release" =~ ^/var/lib/geoestate-releases/frontend-[0-9a-f]{12}-[0-9]{8}T[0-9]{6}Z$ ]] || exit 3
ssh "${sshopts[@]}" "$target" "umask 077; mkdir '$release'; cat > '$release/upload.tgz'" < "$work/upload.tgz"
ssh "${sshopts[@]}" "$target" "umask 077; cat > '$release/upload.sha'" < "$work/upload.sha"
ssh "${sshopts[@]}" "$target" bash -s -- "$release" "$expected" <<'REMOTE'
set -euo pipefail
r=$1; expected=$2; cd "$r"; sha256sum -c upload.sha
python3 - <<'PY'
import tarfile,pathlib
allowed={'dist','SHA256SUMS.json','publish_frontend.py','verify_locations.py','district_boundaries','COMMIT'}
with tarfile.open('upload.tgz') as t:
 for m in t.getmembers():
  p=pathlib.PurePosixPath(m.name)
  if p.is_absolute() or '..' in p.parts or not p.parts or p.parts[0] not in allowed or not(m.isfile() or m.isdir()):raise ValueError('unsafe tar member')
 t.extractall('.',filter='data')
PY
python3 publish_frontend.py publish --dist "$r/dist" --release "$r" --expected-index "$expected"
trap 'python3 "$r/publish_frontend.py" rollback --release "$r"' ERR
python3 - <<'PY'
import hashlib,json,urllib.request
state=json.load(open('publication.json'));base='http://127.0.0.1/'
for p,h in {**{k:v['new'] for k,v in state['files'].items()},**state['preserved']}.items():
 with urllib.request.urlopen(base+p,timeout=10) as f:d=f.read()
 if hashlib.sha256(d).hexdigest()!=h:raise ValueError('HTTP checksum mismatch '+p)
print('All served static bytes verified')
PY
curl -fsS --max-time 10 http://127.0.0.1/health | grep -q healthy
trap - ERR
printf 'Published %s; backup %s\n' "$(cat COMMIT)" "$r"
REMOTE
