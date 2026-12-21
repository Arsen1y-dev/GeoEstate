# Controlled GeoEstate release

GitHub's CI verifies the code (API/ops/parser/frontend/Chromium); `release-bundle.yml` is a manually dispatched, main-ancestor release workflow that re-verifies the exact commit and exports a SHA-256 manifest. The deploy key remains on the Mac; no private SSH credentials in GitHub or repository, no uncontrolled production deploy on every commit.

1. Reconcile current main and the actual live revision. Confirm all CI checks for the exact commit. Trigger the release workflow for that main-ancestor SHA and download its verified bundle. Unpack only the outer artifact directory.
2. Record current live `/var/www/geoestate/index.html` SHA-256. Run `GEOESTATE_SSH_INTERFACE=en0 deploy/release/publish-vps.sh <artifact-dir> <current-sha>` from the Mac (interface override only if needed). The script checks the workflow manifest and ancestry, verifies the received archive, stages every asset with a checksum, backs up replaced files, preserves runtime-managed Engels atlas/archive, changes index last, verifies bytes actually served and API health. On a failed smoke it rolls back to its verified previous index, refusing to clobber a newer revision. It never removes old assets, never updates data/parser/models or restarts services.
3. Run real browser smoke on Mac and mobile layouts, including calculator (predict/explain), radar, analytics, favorites, map/Engels and operator link. If UI regression is found, the release directory contains `publication.json`, backup and `publish_frontend.py rollback --release <release-dir>`. Do not roll back other agents' newer release.
4. API/worker deployments require separate scoped releases with actual mount/commit comparison, data preservation, a qualified canary, backup and rollback. Never rebuild using a stale dirty working tree or replace current database/queues as a consequence of a web release.

The 21 December 2026 web release used the same guarded publisher and verified all 45 deployed static files, preserving 2 runtime data assets. The release script accepts the CI artifact for repeatable future use; the actual VPS build on this day is the locally built, independently verified d5e9f06 revision, not a downloaded CI bundle.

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
