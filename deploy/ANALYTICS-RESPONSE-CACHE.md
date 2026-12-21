# Exact-epoch analytics response cache (optional)

Enable with both `GEOESTATE_ANALYTICS_RESPONSE_CACHE=1` and the existing
`GEOESTATE_ANALYTICS_CACHE_DIR=/absolute/private/volume`. The latter must be
owned by the API user and mode 0700, outside the data tree. This feature is
disabled by default.

The cache stores only the already-public aggregate response, not listing
records. It binds a requested city, period, archive/live mode, local days,
feature-flag state, loaded code and quality version, H3 version, source CSV,
four price/status log paths per relevant city, geography inputs, and monitoring
journal (except for the explicit archive-only request, which never reads it).
Filesystem identities include device, inode, size, mtime and ctime; release
code uses SHA-256. A missing source is itself part of the key. An exact cache
hit is rechecked against the current fingerprint. Detected mutation during
calculation prevents persistence; errors or an unexpectedly unavailable
existing city's data never become a persisted response. There is no stale
fallback. Changing a district boundary forces a new analytics index.

The private cache directory contains at most 24 fixed response slots, each
limited to 1 MiB, plus at most one equally bounded temporary file and an empty
lock file per slot. Workers use a per-slot file lock and atomic replacement.
A crash may leave one disposable temporary file per slot, not a series of
unbounded files. Existing city index snapshots have their own limits.
Do not place this cache within backed-up market data.

## Controlled warming and rollback

After a release is verified and the server has resource headroom, make
one ordinary GET through the local trusted API for the most common city and
period (for example 30 days). Do not start a recursive prewarmer or a frequent
timer; the first request at a genuinely changed epoch still calculates from
source, and the normal collector writes regularly. A same-epoch restart can
reuse the response without loading city indexes. Never publish or reuse an old
response when the source fingerprint changes. A check after collector append
must produce the live new result, even if slower.

Example, run deliberately during an approved maintenance window, not while
radar batch or collection is resource constrained:

```bash
curl -fsS --max-time 120 'http://127.0.0.1:8000/api/v1/market-analytics?city=moscow&period=30' >/dev/null
```

Record separately actual VPS first miss, repeated same-epoch warm requests,
and restart hit with identical source fingerprint. Use public API response
bytes / semantics (and last examined source dates) to verify equality, not just
HTTP 200 or timing. Never infer VPS capacity from a Mac benchmark.

Disable the new cache by removing `GEOESTATE_ANALYTICS_RESPONSE_CACHE=1`;
normal source calculation and normalized index cache continue unmodified.
Only disposable `response-*.json`, `response-*.tmp` and `response-*.lock` in
the private cache directory may be deleted while API is offline. Do not remove
source catalogs, journals or price histories.
