"""Publish only the bounded, redacted outcome of a successful quality check."""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import stat
import tempfile

CITIES = ("moscow", "spb", "saratov", "engels")
MAX_BYTES = 65536
MAX_REPORT_AGE_SECONDS = 3600


def _timestamp(value):
    stamp = datetime.fromisoformat(value)
    if stamp.tzinfo is None:
        raise ValueError("timezone required")
    return stamp.astimezone(timezone.utc)


def load_quality(path):
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError("not a regular report")
        data = stream.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError("oversized report")
    return json.loads(data)


def _count(value):
    return value if type(value) is int and 0 <= value <= 10_000_000 else None


def _observed(raw, checked_at):
    try:
        value = _timestamp(raw)
        return value.isoformat() if value <= checked_at else None
    except (ValueError, TypeError):
        return None


def _city(row, checked_at=None):
    row = row if isinstance(row, dict) else {}
    collect, review = row.get("collection"), row.get("actuality")
    collect = collect if isinstance(collect, dict) else {}
    review = review if isinstance(review, dict) else {}
    quality = row.get("status")
    return {
        "quality": quality if quality in ("ok", "unhealthy", "error") else "unknown",
        "accepted_cards": _count(collect.get("saved")),
        "confirmed_rechecks": _count(review.get("confirmed")),
        "unknown_rechecks": _count(review.get("unknown")),
        "last_collection_at": _observed(collect.get("last_observed_at"), checked_at) if checked_at else None,
        "last_recheck_at": _observed(review.get("last_observed_at"), checked_at) if checked_at else None,
    }


def summarize(quality, now, run_start, upstream):
    verified = None
    rows = {city: _city(None) for city in CITIES}
    window_hours = None
    status, reason = "unknown", "no_valid_report_for_this_run"
    try:
        if quality.get("schema_version") != 1 or quality.get("status") not in {"ok", "unhealthy", "error"}:
            raise ValueError("invalid quality schema")
        stamp = _timestamp(quality["generated_at"])
        if not (run_start <= stamp <= now and (now - stamp).total_seconds() <= MAX_REPORT_AGE_SECONDS):
            raise ValueError("quality report is stale or outside this run")
        verified = stamp.isoformat()
        source_cities = quality.get("cities")
        if isinstance(source_cities, dict):
            rows = {city: _city(source_cities.get(city), stamp) for city in CITIES}
        period = quality.get("window_hours")
        window_hours = period if type(period) in (int, float) and 1 <= period <= 168 else None
        if (quality["status"] == "ok" and upstream == "success"
                and isinstance(source_cities, dict) and set(source_cities) == set(CITIES)
                and all(row["quality"] == "ok" for row in rows.values())):
            status, reason = "ok", None
        else:
            status, reason = "degraded", "quality_check_not_successful"
    except (AttributeError, KeyError, ValueError, TypeError):
        pass
    return {
        "schema_version": 1,
        "generated_at": now.isoformat(),
        "run_started_at": run_start.isoformat(),
        "quality_checked_at": verified,
        "status": status,
        "reason": reason,
        "window_hours": window_hours,
        "cities": rows,
    }


def publish(path, payload):
    handle, tmp = tempfile.mkstemp(prefix=".summary-", dir=path.parent)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            json.dump(payload, stream, sort_keys=True, allow_nan=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--quality", type=Path, required=True)
    cli.add_argument("--output", type=Path, required=True)
    cli.add_argument("--run-start", required=True)
    cli.add_argument("--quality-task-state", required=True)
    args = cli.parse_args(argv)
    try:
        if args.quality.resolve() == args.output.resolve():
            raise ValueError("input and output must be separate")
        now, run_start = datetime.now(timezone.utc), _timestamp(args.run_start)
        if run_start > now:
            raise ValueError("run start cannot be in the future")
        try:
            quality = load_quality(args.quality)
        except (OSError, ValueError, TypeError, RecursionError):
            quality = {}
        payload = summarize(quality, now, run_start, args.quality_task_state)
        publish(args.output, payload)
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        print("Operational summary not refreshed: invalid or unavailable quality report.")
        return 1
    print("Private operational summary refreshed: " + payload["status"])
    return 0 if payload["status"] == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(main())
