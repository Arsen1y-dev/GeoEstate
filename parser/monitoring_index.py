"""Small in-process file indexes for the scheduled Yandex monitor.

Stable inputs share one scan. The changing lifecycle log is still read under
the city's existing lock and merged *before* selecting retries and regular cards.
Offsets are local to this process, never persisted or used as checkpoints.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Any, BinaryIO

from parser.actuality_checker import (
    _apply_saved_state, _clean_opt_str, _normalize_offer_record, _safe_bool, detect_source,
    extract_offer_key,
)
from parser.schema import parse_iso_datetime, utc_now_iso

Stamp = tuple[int, int, int, int, int]


def stamp(stat: os.stat_result) -> Stamp:
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


@dataclass(frozen=True, slots=True)
class Card:
    path: Path
    version: Stamp
    offset: int
    closed: bool
    checked_at: str | None
    batch_timestamp: Any = None

    def summary(self, oid: str) -> dict[str, Any]:
        return {
            "offer_id": oid, "source": "yandex", "is_closed": self.closed,
            "last_checked_at": self.checked_at or utc_now_iso(),
        }

    def read(self, city: str, oid: str, updates: dict[str, Any]) -> dict[str, Any]:
        # A writer ignoring the collector lock must not redirect a saved offset.
        with self.path.open("rb") as f:
            if stamp(os.fstat(f.fileno())) != self.version:
                raise RuntimeError(f"Card file changed during selection: {self.path}")
            f.seek(self.offset)
            row = json.loads(f.readline().decode("utf-8", errors="replace"))
            if stamp(os.fstat(f.fileno())) != self.version:
                raise RuntimeError(f"Card file changed during reading: {self.path}")
        rec = _normalize_offer_record(row, city=city)
        if rec["source"] != "yandex" or rec["offer_id"] != oid:
            raise RuntimeError("Card key changed during selection")
        rec.update(updates)
        return rec


@dataclass(frozen=True, slots=True)
class FileIndex:
    version: Stamp
    seen: set[str]
    cards: dict[str, Card]


@lru_cache(maxsize=3)
def _city_indexes(city_dir: Path) -> dict[Path, FileIndex]:
    # Only the newest version of each file is kept, including for large cities.
    return {}


def _scan(path: Path, version: Stamp, batch: bool) -> FileIndex:
    seen: set[str] = set()
    cards: dict[str, Card] = {}
    with path.open("rb") as f:
        offset = 0
        for line in f:
            start = offset
            offset += len(line)
            try:
                row = json.loads(line.decode("utf-8", errors="replace"))
            except json.JSONDecodeError:
                continue
            if not isinstance(row, dict):
                continue
            if row.get("offer_id") and row.get("source") == "yandex":
                seen.add(f"yandex:{row['offer_id']}")
            elif row.get("url"):
                seen.add(extract_offer_key(str(row["url"])))
            oid = str(row.get("offer_id") or "").strip()
            if not oid or (batch and (not row.get("url") or oid in cards)):
                continue
            if batch and str(row.get("source") or "yandex").strip().lower() != "yandex":
                continue
            source = _clean_opt_str(row.get("source")) or detect_source(str(row.get("url") or ""))
            if source.lower() != "yandex":
                continue
            checked = _clean_opt_str(row.get("last_checked_at")) or _clean_opt_str(row.get("parsed_at"))
            cards[oid] = Card(
                path, version, start, _safe_bool(row.get("is_closed")), checked,
                (row.get("last_checked_at") or row.get("parsed_at")) if batch else None,
            )
        if stamp(os.fstat(f.fileno())) != version or stamp(path.stat()) != version:
            raise RuntimeError(f"Card file changed while indexing: {path}")
    return FileIndex(version, seen, cards)


def city_files(root: Path, city: str, directories: list[Path]) -> dict[Path, FileIndex]:
    """Reuse only unmodified files; canonical order first, then sorted batches."""
    city_dir = (root / city).resolve()
    old = _city_indexes(city_dir)
    current = {}
    for directory in directories:
        path = directory / "details.jsonl"
        try:
            version = stamp(path.stat())
        except FileNotFoundError:
            continue
        cached = old.get(path)
        if cached is None or cached.version != version:
            cached = _scan(path, version, directory != root / city)
        current[path] = cached
    old.clear()
    old.update(current)
    return current


@lru_cache(maxsize=3)
def _snapshot_cache(city_dir: Path) -> "CitySnapshot":
    return CitySnapshot()


class CitySnapshot:
    """A replay cache, not a cursor. Must only be called under the city lock."""

    def __init__(self) -> None:
        self.refs: dict[str, Card] = {}
        self.rows: dict[str, dict[str, Any]] = {}
        self.batch_times: dict[str, datetime | None] = {}
        self.unmatched: set[str] = set()
        self.valid_size = 0
        self.digest: bytes | None = None

    def load(self, root: Path, city: str) -> None:
        city_dir = root / city
        directories = [city_dir, *sorted((root / "batches").glob(f"*/{city}"))]
        files = city_files(root, city, directories)
        refs = {}
        for file in files.values():
            for oid, ref in file.cards.items():
                refs.setdefault(f"{city}:yandex:{oid}", ref)
        try:
            stream = (city_dir / "actuality_state.jsonl").open("rb")
        except FileNotFoundError:
            stream = io.BytesIO()
        with stream:
            self._replay(city_dir, city, refs, stream)

    def _replay(
        self, city_dir: Path, city: str, refs: dict[str, Card], stream: BinaryIO,
    ) -> None:
        # A growing log may have been replaced or repaired in-place. Verify every
        # byte of the old prefix, not just its length/mtime or its final record.
        digest = hashlib.sha256()
        while stream.tell() < self.valid_size:
            chunk = stream.read(min(1024 * 1024, self.valid_size - stream.tell()))
            if not chunk:
                break
            digest.update(chunk)
        incremental = (
            self.digest is not None
            and stream.tell() == self.valid_size
            and digest.digest() == self.digest
            # Legacy records without dates get a fresh fallback timestamp on each scan.
            and all(ref.checked_at and refs.get(key) is ref for key, ref in self.refs.items())
            and self.unmatched.isdisjoint(refs)
        )
        self.digest = None  # Any interrupted refresh must trigger a full replay.
        if not incremental:
            self.rows.clear()
            self.batch_times.clear()
            self.unmatched.clear()
            self.valid_size = 0
            digest = hashlib.sha256()
        for key, ref in refs.items():
            if key not in self.rows:
                self.rows[key] = ref.summary(key.split(":", 2)[2])
                if ref.path.parent != city_dir:
                    self.batch_times[key] = parse_iso_datetime(ref.batch_timestamp)
        self.refs = refs
        stream.seek(self.valid_size)
        complete = True
        for line in stream:
            digest.update(line)
            complete = line.endswith(b"\n")
            try:
                update = json.loads(line.decode("utf-8", errors="replace"))
            except json.JSONDecodeError:
                continue
            if not isinstance(update, dict):
                continue
            source = str(update.get("source") or "yandex").strip().lower()
            if source != "yandex":
                continue
            oid = str(update.get("offer_id") or "").strip()
            key = f"{city}:yandex:{oid}"
            if key not in self.rows:
                self.unmatched.add(key)
            elif key not in self.batch_times:
                _apply_saved_state(self.rows[key], update)
            else:
                old_ts = self.batch_times[key]
                newer = parse_iso_datetime(update.get("last_checked_at") or update.get("checked_at"))
                if newer is None or (old_ts is not None and newer < old_ts):
                    continue
                self.rows[key].update(update)
                self.rows[key]["last_checked_at"] = newer.isoformat()
                self.batch_times[key] = newer
        self.valid_size = stream.tell()
        # Re-read an incomplete last line in full next time: it can be extended.
        if complete:
            self.digest = digest.digest()


def yandex_candidates(root: Path, city: str) -> tuple[dict[str, dict[str, Any]], dict[str, Card]]:
    snapshot = _snapshot_cache((root / city).resolve())
    snapshot.load(root, city)
    return snapshot.rows.copy(), snapshot.refs
