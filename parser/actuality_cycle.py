"""Возобновляемая HTTP-проверка сохранённых карточек по городам и источникам.

Цикл ограничивает число запросов параметром ``batch_size`` на источник, включает
ранее снятые карточки и прекращает обход источника при капче или 401/403/429.
Модуль не запускает браузер и не пытается обходить ограничения площадок.
"""

from __future__ import annotations

import fcntl
import json
import os
from bisect import bisect_left
from collections.abc import Callable, Iterable, Iterator, Mapping
from datetime import datetime, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Any

from parser.actuality_checker import (
    RAW_DATA_ROOT,
    _append_jsonl_line,
    _check_via_http,
    _load_offers_safely,
    _mark_offer_closed_safe,
    _merge_rechecked_offer_safe,
    _normalize_offer_record,
    _safe_bool,
    _safe_float,
)
from parser.config import CITIES_CONFIG
from parser.city_scope import conflicts_with_saratov
from parser.monitoring_index import Card, yandex_candidates
from parser.schema import RealEstateOffer, parse_iso_datetime, utc_now_iso

BLOCK_STATUSES = {401, 403, 429}
UNKNOWN_RETRY_COOLDOWN = timedelta(minutes=30)


def _read_state(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _write_state(path: Path, state: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as stream:
        json.dump(state, stream, ensure_ascii=False, indent=2)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(tmp, path)


def _json_records(path: Path) -> Iterator[dict[str, Any]]:
    if not path.is_file():
        return
    with path.open(encoding="utf-8", errors="replace") as stream:
        for line in stream:
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(row, dict):
                yield row


@lru_cache(maxsize=4096)
def _engels_conflicts(path: Path, version: tuple) -> frozenset:
    # Preserve conflicts even if canonical records win over archived duplicates.
    return frozenset(
        (str(row.get("source") or "yandex").strip().lower(), str(row["offer_id"]).strip())
        for row in _json_records(path)
        if row.get("offer_id") and conflicts_with_saratov(row.get("address"), row.get("url"))
    )


def _saratov_exclusions(root: Path) -> set:
    from parser.city_scope import engels_keys
    excluded = engels_keys(root)
    for path in [root / "saratov/details.jsonl", *(root / "batches").glob("*/saratov/details.jsonl")]:
        if path.is_file():
            stat = path.stat()
            excluded.update(_engels_conflicts(path.resolve(), (stat.st_ino, stat.st_ctime_ns, stat.st_size)))
    return excluded


def _read_extra_city_records(root: Path, city: str) -> Iterator[dict[str, Any]]:
    """Include new collections whose rows are still stored in separate batches."""
    for batch_city in sorted((root / "batches").glob(f"*/{city}")):
        for row in _json_records(batch_city / "details.jsonl"):
            if row.get("offer_id") and row.get("url"):
                yield row


def run_actuality_cycle(
    *,
    cities: list[str] | None = None,
    batch_size: int = 50,
    city_batch_sizes: Mapping[str, int] | None = None,
    raw_root: Path | str = RAW_DATA_ROOT,
    state_path: Path | str | None = None,
    fetcher: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    fetch_batch: Callable[[Iterable[dict[str, Any]]], Iterator[dict[str, Any]]] | None = None,
    only_source: str | None = None,
    include_closed: bool = True,
    retry_unknown: bool = False,
    skip_sources: Iterable[str] = (),
    dry_run: bool = False,
    should_stop: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """Проверить очередные карточки каждого city/source с сохранением курсора.

    Без переданного fetcher выполняется HTTP-запрос. Курсор сохраняет ключ
    следующей карточки и остаётся на ней, если проверку остановила площадка.
    """
    if batch_size < 0:
        raise ValueError("batch_size must be non-negative")
    city_batch_sizes = city_batch_sizes or {}
    if any(size < 0 for size in city_batch_sizes.values()):
        raise ValueError("City batch sizes must be non-negative")
    city_names = [c.lower().strip() for c in (cities or list(CITIES_CONFIG))]
    selected_source = only_source.strip().lower() if only_source is not None else None
    skipped_sources = {str(source).lower().strip() for source in skip_sources}
    unknown_cities = sorted(set(city_names) - set(CITIES_CONFIG))
    if unknown_cities:
        raise ValueError(f"Unknown cities: {unknown_cities}")
    root = Path(raw_root)
    progress_path = (
        Path(state_path) if state_path else root / "actuality_cycle_state.json"
    )
    progress = _read_state(progress_path)
    progress.setdefault("next_keys", {})
    retries = progress.setdefault("unknown_retries", {}) if retry_unknown else {}
    checked_at = utc_now_iso()
    report: dict[str, Any] = {
        "status": "completed",
        "checked_at": checked_at,
        "batch_size_per_source": batch_size,
        "dry_run": dry_run,
        "confirmed_active": [],
        "confirmed_removed": [],
        "price_changes": [],
        "unknown": [],
        "sources": [],
    }
    blocked_sources: set[str] = set()
    if city_batch_sizes:
        report["city_batch_sizes"] = dict(city_batch_sizes)

    for city in city_names:
        if should_stop is not None and should_stop():
            break
        city_dir = root / city
        if not city_dir.exists():
            continue
        lock_path = city_dir / ".collector.lock"
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        with lock_path.open("a", encoding="utf-8") as lock:
            try:
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                report["sources"].append({"city": city, "status": "skipped_locked"})
                continue

            details = city_dir / "details.jsonl"
            # Single-source continuous monitoring needs only closure and retry metadata
            # until the cursor chooses its few cards. Legacy CSV/all-source mode stays intact.
            indexed = selected_source == "yandex" and (
                (details.is_file() and details.stat().st_size > 0)
                or not (city_dir / "details.csv").exists()
            )
            refs: dict[str, Card] = {}
            if indexed:
                candidates, refs = yandex_candidates(root, city)
            else:
                offers = _load_offers_safely(city_dir, city=city, only_source=selected_source)
                # Canonical cards win; archived batch files contribute unseen keys.
                candidates: dict[str, dict[str, Any]] = {}
                for rec in offers.values():
                    source = str(rec.get("source") or "yandex").strip().lower()
                    oid = str(rec.get("offer_id") or "").strip()
                    if oid:
                        candidates[f"{city}:{source}:{oid}"] = rec
                offers.clear()
                extra_timestamps = {}
                for raw in _read_extra_city_records(root, city):
                    source = str(raw.get("source") or "yandex").strip().lower()
                    if selected_source is not None and source != selected_source:
                        continue
                    oid = str(raw.get("offer_id") or "").strip()
                    key = f"{city}:{source}:{oid}"
                    if oid and key not in candidates:
                        candidates[key] = _normalize_offer_record(raw, city=city)
                        extra_timestamps[key] = parse_iso_datetime(
                            raw.get("last_checked_at") or raw.get("parsed_at")
                        )
                for fresh in _json_records(city_dir / "actuality_state.jsonl"):
                    source = str(fresh.get("source") or "yandex").strip().lower()
                    oid = str(fresh.get("offer_id") or "").strip()
                    key = f"{city}:{source}:{oid}"
                    if key in extra_timestamps:
                        old_ts = extra_timestamps[key]
                        fresh_ts = parse_iso_datetime(
                            fresh.get("last_checked_at") or fresh.get("checked_at")
                        )
                        if fresh_ts is None or (old_ts is not None and fresh_ts < old_ts):
                            continue
                        candidates[key].update(fresh)
                        candidates[key]["last_checked_at"] = fresh_ts.isoformat()
                        extra_timestamps[key] = fresh_ts
            by_source: dict[str, list[tuple[str, dict[str, Any]]]] = {}
            excluded = _saratov_exclusions(root) if city == "saratov" else set()
            for key, rec in candidates.items():
                if city == "saratov" and (
                    (str(rec.get("source") or "yandex").strip().lower(), str(rec.get("offer_id")).strip()) in excluded
                    or conflicts_with_saratov(rec.get("address"), rec.get("url"))
                ):
                    continue
                if not include_closed and _safe_bool(rec.get("is_closed")):
                    continue
                source = str(rec.get("source") or "yandex").strip().lower()
                offer_id = str(rec.get("offer_id") or "").strip()
                if offer_id and (selected_source is None or source == selected_source):
                    by_source.setdefault(source, []).append((key, rec))

            state_entries: list[dict[str, Any]] = []
            price_entries: list[dict[str, Any]] = []
            candidates.clear()
            for source in sorted(by_source):
                records = by_source.pop(source)
                if should_stop is not None and should_stop():
                    break
                records.sort(key=lambda pair: pair[0])
                cursor_key = f"{city}:{source}"
                next_keys = progress["next_keys"]
                if source in skipped_sources or source in blocked_sources:
                    report["sources"].append(
                        {
                            "city": city,
                            "source": source,
                            "available": len(records),
                            "selected": 0,
                            "checked": 0,
                            "stopped_on_block": False,
                            "skipped": True,
                            "skip_reason": "blocked_earlier_city"
                            if source in blocked_sources
                            else "skip_sources",
                        }
                    )
                    continue
                count = min(city_batch_sizes.get(city, batch_size), len(records))
                pending = retries.setdefault(cursor_key, {}) if retry_unknown else {}
                retry_selected = []
                if pending:
                    eligible = dict(records)
                    for key, retry in list(pending.items()):
                        rec = eligible.get(key)
                        latest = (
                            parse_iso_datetime(rec.get("last_checked_at")) if rec else None
                        )
                        attempted = parse_iso_datetime(retry.get("checked_at"))
                        if rec is None or (
                            latest is not None and attempted is not None and latest > attempted
                        ):
                            del pending[key]
                    due = sorted(
                        (
                            key for key, retry in pending.items()
                            if retry["due_at"] <= checked_at
                        ),
                        key=lambda key: pending[key]["due_at"],
                    )
                    retry_limit = max(1, count // 2) if count else 0
                    retry_selected = [(key, eligible[key]) for key in due[:retry_limit]]
                regular = (
                    [(key, rec) for key, rec in records if key not in pending]
                    if pending else records
                )
                index = [key for key, _ in regular]
                offset = (
                    bisect_left(index, next_keys.get(cursor_key, "")) % len(index)
                    if index else 0
                )
                regular_count = min(count - len(retry_selected), len(regular))
                selected = retry_selected + [
                    regular[(offset + i) % len(regular)] for i in range(regular_count)
                ]
                if indexed:
                    selected = [
                        (key, refs[key].read(city, key.split(":", 2)[2], rec))
                        for key, rec in selected
                    ]
                source_report = {
                    "city": city,
                    "source": source,
                    "available": len(records),
                    "selected": len(selected),
                    "checked": 0,
                    "stopped_on_block": False,
                    "skipped": False,
                }
                if retry_unknown:
                    source_report.update(retry_checked=0, retry_resolved=0)
                regular_advance = 0
                probes = fetch_batch(rec for _, rec in selected) if fetch_batch else None
                for key, rec in selected:
                    if should_stop is not None and should_stop():
                        source_report["status"] = "stopped"
                        break
                    oid = str(rec.get("offer_id") or "").strip()
                    url = str(rec.get("url") or "")
                    now = utc_now_iso()
                    if probes is not None:
                        probe = next(probes, None)
                        if probe is None:
                            source_report["status"] = "stopped"
                            break
                    else:
                        probe = fetcher(rec) if fetcher else _check_via_http(url, source=source)
                    status = str(probe.get("status") or "unknown").lower()
                    http_status = probe.get("http_status")
                    is_block = probe.get("captcha") or http_status in BLOCK_STATUSES
                    if is_block:
                        status = "unknown"
                    source_report["checked"] += 1
                    is_retry = key in pending
                    if retry_unknown and is_retry:
                        source_report["retry_checked"] += 1
                    is_active = status == "active" and probe.get("price") is not None
                    item = {
                        "city": city,
                        "source": source,
                        "offer_id": oid,
                        "url": url,
                        "checked_at": now,
                        "message": probe.get("message", ""),
                        "http_status": http_status,
                        "check_method": probe.get("check_method"),
                    }
                    if is_active:
                        fresh_data = dict(rec)
                        fresh_data["price"] = _safe_float(probe.get("price"))
                        fresh_data["is_closed"] = False
                        fresh_offer = RealEstateOffer(**fresh_data)
                        updated, changed = _merge_rechecked_offer_safe(
                            rec, fresh_offer, checked_at=now
                        )
                        item.update({"price": updated.price, "is_closed": False})
                        report["confirmed_active"].append(item)
                        if changed:
                            report["price_changes"].append(item)
                            price_entries.append(
                                {
                                    "city": city,
                                    "source": source,
                                    "offer_id": oid,
                                    "price": float(updated.price),
                                    "is_closed": 0,
                                    "checked_at": now,
                                }
                            )
                        state_entries.append(
                            {
                                "city": city,
                                "source": source,
                                "offer_id": oid,
                                "is_closed": False,
                                "last_checked_at": updated.last_checked_at,
                                "closed_at": updated.closed_at,
                                "days_on_market": updated.days_on_market,
                                "price": updated.price,
                                "price_old": updated.price_old,
                                "price_change_pct": updated.price_change_pct,
                                "price_per_m2": updated.price_per_m2,
                            }
                        )
                    elif status == "closed":
                        updated = _mark_offer_closed_safe(rec, checked_at=now)
                        item.update(
                            {
                                "price": updated.price,
                                "is_closed": True,
                                "previously_closed": bool(rec.get("is_closed")),
                            }
                        )
                        report["confirmed_removed"].append(item)
                        state_entries.append(
                            {
                                "city": city,
                                "source": source,
                                "offer_id": oid,
                                "is_closed": True,
                                "last_checked_at": updated.last_checked_at,
                                "closed_at": updated.closed_at,
                                "days_on_market": updated.days_on_market,
                                "price": updated.price,
                                "price_old": updated.price_old,
                                "price_change_pct": updated.price_change_pct,
                                "price_per_m2": updated.price_per_m2,
                            }
                        )
                        if updated.price is not None and not item["previously_closed"]:
                            price_entries.append(
                                {
                                    "city": city,
                                    "source": source,
                                    "offer_id": oid,
                                    "price": float(updated.price),
                                    "is_closed": 1,
                                    "checked_at": now,
                                }
                            )
                    else:
                        item["reason"] = (
                            "captcha_or_rate_limit" if is_block else "unconfirmed"
                        )
                        report["unknown"].append(item)

                    if is_block:
                        source_report["stopped_on_block"] = True
                        source_report["block_reason"] = (
                            "captcha" if probe.get("captcha") else f"http_{http_status}"
                        )
                        blocked_sources.add(source)
                        break
                    if not is_retry:
                        regular_advance += 1
                    if retry_unknown:
                        if is_active or status == "closed":
                            if pending.pop(key, None) is not None:
                                source_report["retry_resolved"] += 1
                        else:
                            due_at = now
                            if is_retry:
                                due_at = (
                                        datetime.fromisoformat(now) + UNKNOWN_RETRY_COOLDOWN
                                ).isoformat()
                            pending[key] = {"checked_at": now, "due_at": due_at}

                if index:
                    next_keys[cursor_key] = index[(offset + regular_advance) % len(index)]
                if retry_unknown:
                    source_report["retry_pending"] = len(pending)
                report["sources"].append(source_report)
            by_source.clear()

            if not dry_run and state_entries:
                state_file = city_dir / "actuality_state.jsonl"
                for entry in state_entries:
                    _append_jsonl_line(state_file, entry)
                history_file = city_dir / "price_history.jsonl"
                for entry in price_entries:
                    _append_jsonl_line(history_file, entry)

    progress["updated_at"] = utc_now_iso()
    if not dry_run:
        _write_state(progress_path, progress)
    report["progress_file"] = str(progress_path)
    return report
