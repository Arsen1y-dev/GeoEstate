# Controlled GeoEstate release

GitHub's CI verifies the code (API/ops/parser/frontend/Chromium); `release-bundle.yml` is a manually dispatched, main-ancestor release workflow that re-verifies the exact commit and exports a SHA-256 manifest. The deploy key remains on the Mac; no private SSH credentials in GitHub or repository, no uncontrolled production deploy on every commit.

1. Reconcile current main and the actual live revision. Confirm all CI checks for the exact commit. Trigger the release workflow for that main-ancestor SHA and download its verified bundle. Unpack only the outer artifact directory.
2. Record current live `/var/www/geoestate/index.html` SHA-256. Run `GEOESTATE_SSH_INTERFACE=en0 deploy/release/publish-vps.sh <artifact-dir> <current-sha>` from the Mac (interface override only if needed). The script checks the workflow manifest and ancestry, verifies the received archive, stages every asset with a checksum, backs up replaced files, preserves runtime-managed Engels atlas/archive, changes index last, verifies bytes actually served and API health. On a failed smoke it rolls back to its verified previous index, refusing to clobber a newer revision. It never removes old assets, never updates data/parser/models or restarts services.
3. Run real browser smoke on Mac and mobile layouts, including calculator (predict/explain), radar, analytics, favorites, map/Engels and operator link. If UI regression is found, the release directory contains `publication.json`, backup and `publish_frontend.py rollback --release <release-dir>`. Do not roll back other agents' newer release.
4. API/worker deployments require separate scoped releases with actual mount/commit comparison, data preservation, a qualified canary, backup and rollback. Never rebuild using a stale dirty working tree or replace current database/queues as a consequence of a web release.

The 21 December 2026 web release used the same guarded publisher and verified all 45 deployed static files, preserving 2 runtime data assets. The earlier d5e9f06 release was locally built and independently verified; the re-audit geography release 9303bee was deployed from the successful GitHub Actions bundle (run 50878055889) and verified again on VPS.

### Address index gate (21 December 2026)

CI checks every published Moscow, SPb and Saratov address, area and metro point
and the calculator's default presets against the complete pinned district
collection. Only a point strictly inside one district is admitted; holes,
edges, overlaps, malformed records and unknown city indices fail closed.
Use `python3 deploy/release/verify_locations.py --boundaries
ml_service/api/district_boundaries --locations web/public/locations --presets
web/src/data/city-presets.json` before building. Add
`--identical-to web/public/locations` with `--locations web/dist/locations`
after building. The release wrapper repeats this against the exact release
commit, before SSH. The remote publisher verifies geometry before any write
and compares served checksums after publishing. For a manually staged,
already-verified artifact, place `verify_locations.py` beside
`publish_frontend.py` and copy the exact commit's
`ml_service/api/district_boundaries/` to the private release directory as
`district_boundaries/` before invoking manifest/publish. No Engels index
may be added without validated city geometry and a matching new check.

The optional `--filter-into` operation requires a new private directory
outside the checkout. It writes the rejected rows and source/geometry hashes
there before overwriting only the public search indices. It does not edit
listings, prices, archives, or training data.
## API code artifact and controlled rollback

The same successful manual CI release now also packages **only tracked** `ml_service/api` source: `api.tar.gz` in the checksummed bundle (no private model weights, raw CSV/JSONL, database, parser files or credentials). From the verified bundle, stage on VPS using a new root-owned release path:

```sh
python3 prepare_api_overlay.py <bundle-dir> /var/lib/geoestate-releases/api-<commit>-<UTC>
```

The staged JSON/YAML overlay adds only a read-only bind for `/app/ml_service/api`; its archive checker rejects out-of-scope paths, symlinks, duplicate entries and bad checksums. This does not start or recreate anything.

Before considering activation, inspect the current ML container ID, image ID, mount mode and Compose project/config-file labels. Preserve its exact existing chain (do **not** substitute the local dirty repository). At 19:09 UTC on 21 December 2026 it was:

```sh
cd /opt/geoestate
old=(docker compose -p geoestate -f docker-compose.yml -f compose.vps.yml \
  -f /var/lib/geoestate-releases/dec21-engels/compose.engels.yml \
  -f /var/lib/geoestate-releases/radar-cache-20261221/quality.yml)
new=("${old[@]}" -f /var/lib/geoestate-releases/api-<commit>-<UTC>/api-overlay.yml)
```

Re-read the live chain immediately before release; examples are not perpetual server configuration. Confirm the new merged Compose definition differs only in the source of the API bind (run `config --format json` for both in a private temporary directory with mode 0700, never print the expanded config; compare after removing exactly the API mount from each). Verify the existing read-only quality cache, radar batch, trainer override and model/data/queues are otherwise identical; confirm image unchanged. Execute source fixture tests, verify mounted source file hashes and canary under production resource guards before any activation; defer if no qualified window. Canaries must grant no new network or data write access; test against a separate read-only copy if an endpoint cannot guarantee write-free behavior.

Guarded activation after independent accepted canary and all CI checks: verify current container ID/chain still equal the recorded baseline; recreate **only** ML API with `"${new[@]}" up -d --no-deps --no-build --pull never --force-recreate ml_service`. Check actual mount destination/source, image ID, healthy status, all three model hashes, model-info, representative prediction/explain + repeated calculation ID, foreign-point refusal, map/radar/analytics, and a complete later monitoring cycle. If a check fails and current revision is still this release, restore the exact previous chain with `"${old[@]}" up -d --no-deps --no-build --pull never --force-recreate ml_service` and check its IDs/health/API again. Never use `docker compose down`, terminate/replace monitoring, or mutate the source directories, database or queues. Record the old chain and time; do not assume future versions use the example. This is a staged release process: the archive, tests and rollback instructions do not prove an actual functional API canary/restart or rollback occurred.
