"""Private, expendable snapshot of the analytics reader's normalized city state."""

from __future__ import annotations

import hashlib
import json
import os
import stat
import tempfile
from functools import lru_cache
from importlib.metadata import version
from pathlib import Path

MAX_BYTES = 96 * 1024 * 1024
SCHEMA = 'GeoEstate/analytics/v2'
CHUNK_ROWS = 1024
MAX_LINE_BYTES = 4 * 1024 * 1024


@lru_cache(maxsize=1)
def algorithm():
    digest = hashlib.sha256(f'{SCHEMA}/{version("h3")}'.encode())
    for module in ('analytics_snapshot', 'offer_quality', 'market_analytics', 'market_map', 'radar_readonly', 'valuation_catalog'):
        digest.update(content_digest(Path(__file__).with_name(module + '.py')))
    return digest.hexdigest()


def content_digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').digest()


def cache_file(city, root):
    base = os.environ.get('GEOESTATE_ANALYTICS_CACHE_DIR')
    if not base:
        return None  # Explicit opt-in; production must provision a private volume.
    directory = Path(base).expanduser()
    if not directory.is_absolute() or directory.resolve().is_relative_to(root.resolve()):
        return None
    scope = hashlib.sha256(os.fsencode(root.resolve())).hexdigest()[:16]
    return directory / f'{city}-{scope}.index'


def _read(stream, read_rows):
    expected = stream.read(32)
    digest = hashlib.sha256()
    remaining = MAX_BYTES - 32

    def read_line():
        nonlocal remaining
        raw = stream.readline(min(MAX_LINE_BYTES, remaining) + 1)
        if not raw:
            return None
        if not raw.endswith(b'\n') or len(raw) > min(MAX_LINE_BYTES, remaining):
            raise ValueError('invalid analytic snapshot frame size')
        remaining -= len(raw)
        digest.update(raw)
        return json.loads(raw)

    header = read_line()

    def chunks():
        while (rows := read_line()) is not None:
            if not isinstance(rows, list) or not 1 <= len(rows) <= CHUNK_ROWS:
                raise ValueError('invalid analytic snapshot frame')
            yield rows

    result = read_rows(header, chunks())
    if result is None or digest.digest() != expected:
        return None
    return result


def restore(path, read_rows):
    try:
        # Nonblocking and NOFOLLOW: a malformed cache path cannot block serving.
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        with os.fdopen(fd, 'rb') as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                    or info.st_mode & 0o077 or info.st_size > MAX_BYTES):
                return None
            return _read(stream, read_rows)
    except (OSError, ValueError, TypeError, RecursionError):
        return None


def store(path, header, rows, current):
    """Atomic replacement: concurrent readers never see a partially written index."""
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=path.name + '.', delete=False) as tmp:
            name = Path(tmp.name)
            try:
                digest = hashlib.sha256()
                tmp.write(bytes(32))

                def write_frame(value):
                    payload = json.dumps(value, separators=(',', ':'), allow_nan=False).encode('ascii') + b'\n'
                    if len(payload) > MAX_LINE_BYTES or tmp.tell() + len(payload) > MAX_BYTES:
                        raise ValueError('analytic snapshot too large')
                    tmp.write(payload)
                    digest.update(payload)

                write_frame(header)
                chunk = []
                for row in rows:
                    chunk.append(row)
                    if len(chunk) == CHUNK_ROWS:
                        write_frame(chunk)
                        chunk.clear()
                if chunk:
                    write_frame(chunk)
                tmp.seek(0)
                tmp.write(digest.digest())
                tmp.flush()
                os.fsync(tmp.fileno())
                tmp.close()
                if current():
                    os.replace(name, path)
            finally:
                name.unlink(missing_ok=True)
    except (OSError, ValueError):
        # Unwritable or full filesystems retain the uncached service behavior.
        pass
