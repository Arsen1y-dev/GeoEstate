"""Small exact-epoch response cache. Disposable; no fallback to older market results."""
from __future__ import annotations

import hashlib
import fcntl
import json
import os
import stat
from pathlib import Path
from threading import Lock

from fastapi.encoders import jsonable_encoder

SCHEMA = 'GeoEstate/market-response/v1'
SLOTS = 24
MAX_BYTES = 1024 * 1024
_locks = tuple(Lock() for _ in range(SLOTS))


def signature(path: Path):
    # Local filesystem ctime detects rewrites even when the previous mtime is restored.
    try:
        s = path.stat()
        return (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)
    except FileNotFoundError:
        return None


def source_token(paths, other):
    """Fingerprint every declared dependency, including absence, and the request clock."""
    try:
        raw = json.dumps([SCHEMA, other, [(str(p), signature(p)) for p in paths]],
                         ensure_ascii=True, separators=(',', ':'), allow_nan=False).encode()
        return hashlib.sha256(raw).hexdigest()
    except (OSError, ValueError, TypeError):
        return None


def code_epoch(paths):
    """Digest loaded-release code; a hot overwrite is never treated as new loaded code."""
    try:
        before = tuple(signature(p) for p in paths)
        if any(s is None for s in before):
            return None
        digest = hashlib.sha256()
        for p in paths:
            digest.update(str(p).encode())
            with p.open('rb') as f:
                digest.update(hashlib.file_digest(f, 'sha256').digest())
        if before != tuple(signature(p) for p in paths):
            return None
        return (digest.hexdigest(), before)
    except OSError:
        return None


def location(root, city, period, scope):
    base = os.environ.get('GEOESTATE_ANALYTICS_CACHE_DIR')
    if os.environ.get('GEOESTATE_ANALYTICS_RESPONSE_CACHE') != '1' or not base:
        return None
    directory = Path(base)
    if not directory.is_absolute():
        return None
    try:
        directory = directory.resolve()
        if directory.is_relative_to(root.resolve()):
            return None
        # Fixed slots give a strict bound even for random periods/scopes.
        identity = hashlib.sha256(f'{root.resolve()}:{city}:{period}:{scope}'.encode()).digest()
        slot = int.from_bytes(identity[:4], 'big') % SLOTS
        return directory / f'response-{slot:02d}.json', slot
    except (OSError, RuntimeError, ValueError):
        return None


def read(path, token):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        with os.fdopen(fd, 'rb') as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                    or info.st_mode & 0o077 or info.st_size > MAX_BYTES):
                return None
            expected = stream.read(32)
            raw = stream.read(MAX_BYTES)
        if len(raw) + 32 > MAX_BYTES or hashlib.sha256(raw).digest() != expected:
            return None
        item = json.loads(raw)
        if item.get('token') != token or not isinstance(item.get('payload'), dict):
            return None
        return item['payload']
    except (OSError, ValueError, TypeError, AttributeError, RecursionError):
        return None


def write(path, token, payload, current):
    try:
        raw = json.dumps({'token': token, 'payload': jsonable_encoder(payload)},
                         ensure_ascii=True, separators=(',', ':'), allow_nan=False).encode()
        if len(raw) + 32 > MAX_BYTES:
            return
        path.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
        info = path.parent.stat()
        if info.st_uid != os.getuid() or info.st_mode & 0o077:
            return  # never persist unless the volume is private to the API user
        # Fixed per-slot lock and temporary filename: bounded storage even
        # if a worker is killed after writing but before atomic publication.
        lock_path = path.with_suffix('.lock')
        lock_fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        with os.fdopen(lock_fd, 'rb+') as lock:
            info = os.fstat(lock.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                return
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            name = path.with_suffix('.tmp')
            name.unlink(missing_ok=True)
            fd = os.open(name, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
            try:
                with os.fdopen(fd, 'wb') as out:
                    out.write(hashlib.sha256(raw).digest())
                    out.write(raw)
                    out.flush()
                    os.fsync(out.fileno())
                if current() == token:
                    os.replace(name, path)
            finally:
                name.unlink(missing_ok=True)
    except (OSError, ValueError, TypeError, RecursionError):
        pass


def exact_response(location, fingerprint, producer, cacheable):
    """Cache only an unchanging epoch; source errors and unstable results never persist."""
    if location is None:
        return producer()
    path, slot = location
    with _locks[slot]:
        token = fingerprint()
        if token is None:
            return producer()
        result = read(path, token)
        if result is not None and fingerprint() == token:
            return result
        result = producer()
        if fingerprint() == token and cacheable(result):
            write(path, token, result, fingerprint)
        return result
