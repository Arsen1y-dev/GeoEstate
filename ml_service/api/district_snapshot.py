"""Private, replaceable district index, never stored beside the market exports.

Only anonymous per-district samples are persisted. Nothing is executed on load.
A source digest covers both data and extraction code. On each process's first GET
we check the bytes, then use detailed file identities for the in-process fast path.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path

MAX_BYTES = 128 * 1024 * 1024
SCHEMA = b"GeoEstate/districts/v1"
ALGORITHM = tuple(Path(__file__).with_name(name + '.py') for name in (
    'market_districts', 'district_snapshot', 'market_analytics', 'market_map',
    'radar_readonly', 'valuation_catalog', 'offer_quality',
))


def cache_file(city: str, data_root: Path) -> Path | None:
    base = os.environ.get('GEOESTATE_DISTRICT_CACHE_DIR')
    if base == '':
        return None
    if base is None:
        parent = Path.home() / 'Library/Caches' if sys.platform == 'darwin' else Path(
            os.environ.get('XDG_CACHE_HOME') or Path.home() / '.cache')
        directory = parent / 'GeoEstate' / 'districts'
    else:
        directory = Path(base).expanduser()
    if not directory.is_absolute() or directory.resolve().is_relative_to(data_root.resolve()):
        return None
    scope = hashlib.sha256(os.fsencode(data_root.resolve())).hexdigest()[:16]
    return directory / f'{city}-{scope}.index'


def fingerprint(city: str, sources: tuple[Path, ...]) -> bytes:
    digest = hashlib.sha256(SCHEMA + b'/' + city.encode('ascii'))
    for path in (*sources, *ALGORITHM):
        try:
            with path.open('rb') as stream:
                item = hashlib.file_digest(stream, 'sha256').digest()
        except FileNotFoundError:
            item = bytes(32)  # a missing optional log is not an empty log
        digest.update(item)
    return digest.digest()


def restore(path: Path, version: bytes):
    """Treat absent, partial, oversized, malformed or stale caches as misses."""
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_BYTES:
            return None
        with path.open('rb') as stream:
            if stream.read(32) != version:
                return None
            expected = stream.read(32)
            payload = stream.read(MAX_BYTES + 1)
        if len(payload) > MAX_BYTES or hashlib.sha256(payload).digest() != expected:
            return None
        return json.loads(payload)
    except (OSError, ValueError, RecursionError):
        return None


def store(path: Path, version: bytes, samples: dict):
    """Atomic replacement: readers see a whole old or new snapshot, not a mix."""
    try:
        payload = json.dumps(samples, separators=(',', ':'), allow_nan=False).encode('ascii')
        if len(payload) + 64 > MAX_BYTES:
            return
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=path.name + '.', delete=False) as tmp:
            name = Path(tmp.name)
            try:
                tmp.write(version + hashlib.sha256(payload).digest())
                tmp.write(payload)
                tmp.flush()
                os.fsync(tmp.fileno())
                tmp.close()
                os.replace(name, path)
            finally:
                name.unlink(missing_ok=True)
    except (OSError, ValueError):
        # A read-only filesystem is supported: the live calculation still works.
        pass
