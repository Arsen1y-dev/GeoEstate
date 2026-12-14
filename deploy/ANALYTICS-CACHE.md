# Optional restart cache for market analytics

`GEOESTATE_ANALYTICS_CACHE_DIR` opts into a derived on-disk city index.
Leave it unset (or empty) to keep existing behavior. Set an absolute private
directory (0700, owned by the API user) **outside** the market data directory.
On a container deployment mount that directory separately across restarts. Do
not share it with another service, commit it, copy it between machines or put
it in backups. Files are created 0600; only normalized offer identifiers,
areas, H3 cells, timestamps and price/status observations are stored. No
street addresses or URLs are stored.

A normal analytics GET builds missing indexes; there is no startup job or
background warm-up. To prepare them during an explicit maintenance window,
make one normal GET directly to the local API (not through the public
reverse-proxy timeout) with the option enabled. The first calculation from
scratch still has to parse all three cities and can take longer while writing
the indexes. This cost is not part of the restart-cache timing. Provision
space for three snapshots (at most 96 MiB each) and three same-directory
temporary replacements in unusual overlapping builds. Unwritable or oversized
indexes are ignored. Deleting these disposable files when the API is inactive
has no impact on the collected history.

A fresh process checks code/version, data identities, CSV SHA-256, JSONL
SHA-256 and the snapshot checksum. JSONL growth is reused only when the old
prefix digest matches and the capped tail contains complete lines. A new
or replaced file, partial tail, changed prefix or growth over 1 MiB per log
causes the full live read. The live path checks source identities a second
time before publishing; concurrent snapshot writers replace atomically and
never mix frames between files. Ordinary append updates do not write snapshots,
so older snapshots can expire after enough accumulation. The next restart
then pays the original cost once and opportunistically writes a new snapshot.
