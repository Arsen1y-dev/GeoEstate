"""Run GeoEstate collection and actuality work, appending one summary per run."""

from __future__ import annotations

import argparse
import csv
import fcntl
import json
import logging
import os
import signal
from collections import Counter, deque
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Event
from time import monotonic, sleep
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data" / "raw"
MONITORING = ROOT / "data" / "monitoring"
BLOCK_COOLDOWN = timedelta(days=1)
LOCAL_ZONE = ZoneInfo("Europe/Saratov")
ACTUALITY_FIELDS = (
    "confirmed_active",
    "confirmed_removed",
    "newly_removed",
    "price_changes",
    "unknown",
)
PAGE_LOAD_TIMEOUT = {"cian": 10}
YANDEX_CHECK_INTERVAL = 0.72
INTERACTIVE_CHECKS_PER_BROWSER = 3
INTERACTIVE_CHECK_INTERVAL = 3.0
CHECK_CITIES = ("moscow", "spb", "saratov")


def _append(event: dict) -> None:
    line = json.dumps(event, ensure_ascii=False) + "\n"
    with (MONITORING / "runs.jsonl").open("a", encoding="utf-8") as file:
        file.write(line)
        file.flush()
        os.fsync(file.fileno())
    _write_csv_summary()
    print(line, end="", flush=True)


def _recent_blocks(now: datetime, link_attempts: dict[str, float] | None = None) -> set[str]:
    path = MONITORING / "runs.jsonl"
    if not path.exists():
        return set()
    confirmed_at = None
    try:
        confirmed_at = datetime.fromisoformat(
            (MONITORING / "yandex-access-confirmed-at").read_text(encoding="utf-8").strip()
        )
        if confirmed_at.tzinfo is None or confirmed_at > now:
            confirmed_at = None
    except (FileNotFoundError, ValueError):
        pass
    blocked = set()
    with path.open(encoding="utf-8") as file:
        for line in file:
            try:
                event = json.loads(line)
                finished_at = datetime.fromisoformat(event["finished_at"])
            except (ValueError, KeyError, TypeError):
                continue
            if finished_at.tzinfo is None:
                continue
            if link_attempts is not None:
                _read_discovery_attempts(event, finished_at, link_attempts)
            if now - finished_at < BLOCK_COOLDOWN:
                sources = set(event.get("blocked_sources", []))
                if confirmed_at and finished_at < confirmed_at:
                    sources.discard("yandex")
                blocked.update(sources)
    return blocked


def _read_discovery_attempts(event: dict, finished: datetime, attempts: dict[str, float]) -> None:
    """Recover known catalog attempts without replaying requests after a restart."""
    pilot = event.get("kind") == "link_discovery"
    rows = event.get("discovery")
    if not pilot:
        collection = event.get("collection")
        rows = [row.get("link_discovery") for row in collection if isinstance(row, dict)] if isinstance(collection, list) else []
    if not isinstance(rows, list):
        return
    for row in rows:
        if not isinstance(row, dict) or row.get("city") not in CHECK_CITIES:
            continue
        try:
            at = datetime.fromisoformat(row["attempted_at"])
        except KeyError:
            if not pilot or row.get("status") not in {"ok", "no_confirmed_cards", "blocked", "unavailable", "failed"}:
                continue
            at = finished  # Older one-shot output did not record per-city times.
        except (TypeError, ValueError):
            continue
        if at.tzinfo is not None and at <= finished:
            city = row["city"]
            attempts[city] = max(attempts.get(city, 0), at.timestamp())


def _write_csv_summary() -> None:
    columns = [
        "started_at",
        "finished_at",
        "run",
        "action",
        "city",
        "source",
        "status",
        "pending_before",
        "parsed",
        "unavailable_on_collection",
        "checked",
        *ACTUALITY_FIELDS,
    ]
    path = MONITORING / "history.csv"
    temp = path.with_suffix(".tmp")
    with (
        (MONITORING / "runs.jsonl").open(encoding="utf-8") as events,
        temp.open("w", encoding="utf-8-sig", newline="") as output,
    ):
        writer = csv.DictWriter(output, fieldnames=columns)
        writer.writeheader()
        for line in events:
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            common = {"run": event.get("run")}
            for key in ("started_at", "finished_at"):
                value = event.get(key)
                if value:
                    common[key] = (
                        datetime.fromisoformat(value).astimezone(LOCAL_ZONE).isoformat()
                    )
            collection = event.get("collection", [])
            for row in collection if isinstance(collection, list) else [collection]:
                writer.writerow(
                    {
                        **common,
                        "action": "collection",
                        "city": row.get("city"),
                        "source": row.get("source", "yandex"),
                        "status": "blocked"
                        if row.get("captcha_stopped")
                        else row.get("status"),
                        "pending_before": row.get("pending_before"),
                        "parsed": row.get("success"),
                        "unavailable_on_collection": row.get("closed_skipped"),
                    }
                )
            for row in event.get("actuality", []):
                writer.writerow(
                    {
                        **common,
                        "action": "actuality",
                        **{
                            key: row.get(key)
                            for key in (
                                "city",
                                "source",
                                "status",
                                "checked",
                                *ACTUALITY_FIELDS,
                            )
                        },
                    }
                )
    os.replace(temp, path)


def _run_actuality(
    batch_size: int,
    blocked: set[str],
    event: dict,
    should_stop: Callable[[], bool] | None,
    *,
    only_source: str | None = None,
    include_closed: bool = True,
    retry_unknown: bool = False,
    city_batch_sizes: dict[str, int] | None = None,
) -> None:
    from parser.actuality_cycle import BLOCK_STATUSES, run_actuality_cycle
    from parser.actuality_checker import _check_via_http
    from parser.browser_actuality import check_offer_page
    from parser.collection_cycle import (
        create_standard_driver,
        interactive_browser,
        wait_for_yandex_captcha,
    )
    from requests import Session

    driver = None
    headed = interactive_browser()
    use_http = only_source == "yandex" and not headed
    browser_checks = 0
    next_browser_check = 0.0
    page_timeout = 30
    next_yandex_check = 0.0
    blocked_during_batch = Event()

    def wait_for_request():
        nonlocal next_yandex_check
        sleep(max(0.0, next_yandex_check - monotonic()))
        if blocked_during_batch.is_set() or (should_stop is not None and should_stop()):
            return False
        next_yandex_check = monotonic() + YANDEX_CHECK_INTERVAL
        return True

    def fetch(record):
        nonlocal driver, page_timeout, browser_checks, next_browser_check
        if headed and driver is not None and browser_checks >= INTERACTIVE_CHECKS_PER_BROWSER:
            driver.quit()
            driver = None
        if driver is None:
            driver = create_standard_driver()
            page_timeout = 30
            browser_checks = 0
        browser_checks += 1
        timeout = PAGE_LOAD_TIMEOUT.get(record.get("source"), 30)
        if timeout != page_timeout:
            driver.set_page_load_timeout(timeout)
            page_timeout = timeout
        delay = 0 if use_http else INTERACTIVE_CHECK_INTERVAL
        if headed and record.get("source") == "yandex":
            now = monotonic()
            scheduled_start = max(now, next_browser_check)
            delay = scheduled_start - now
            next_browser_check = scheduled_start + INTERACTIVE_CHECK_INTERVAL
        return check_offer_page(
            driver, record, delay=delay,
            after_load=(
                (lambda session: wait_for_yandex_captcha(session, should_stop))
                if record.get("source") == "yandex" and headed
                else None
            ),
        )

    def fetch_http(record, session):
        probe = _check_via_http(
            record["url"], "yandex", timeout=5, session=session, require_same_offer=True
        )
        if probe.get("captcha") or probe.get("http_status") in BLOCK_STATUSES:
            blocked_during_batch.set()
        return probe

    def resolve_http(record, future):
        probe = future.result()
        status = probe.get("http_status")
        if (
            probe.get("needs_selenium")
            and status is not None
            and 200 <= status < 400
            and not probe.get("captcha")
            and wait_for_request()
        ):
            result = fetch(record)
            if result.get("captcha") or result.get("http_status") in BLOCK_STATUSES:
                blocked_during_batch.set()
            return result
        return probe

    def fetch_batch(records):
        pending = deque()
        for index, record in enumerate(records):
            if len(pending) == len(sessions):
                yield resolve_http(*pending.popleft())
            if not wait_for_request():
                break
            session = sessions[index % len(sessions)]
            pending.append((record, executor.submit(fetch_http, record, session)))
        while pending:
            yield resolve_http(*pending.popleft())

    with ExitStack() as cleanup:
        if use_http:
            sessions = [cleanup.enter_context(Session()) for _ in range(2)]
            executor = cleanup.enter_context(ThreadPoolExecutor(max_workers=len(sessions)))
        cleanup.callback(lambda: driver.quit() if driver is not None else None)
        report = run_actuality_cycle(
            batch_size=batch_size,
            city_batch_sizes=city_batch_sizes,
            raw_root=RAW,
            state_path=MONITORING / "actuality-progress.json",
            fetcher=fetch,
            fetch_batch=fetch_batch if use_http else None,
            only_source=only_source,
            include_closed=include_closed,
            retry_unknown=retry_unknown,
            skip_sources=blocked,
            should_stop=should_stop,
        )
    counts = {
        key: Counter((row["city"], row["source"]) for row in report[key])
        for key in ACTUALITY_FIELDS
        if key != "newly_removed"
    }
    counts["newly_removed"] = Counter(
        (row["city"], row["source"])
        for row in report["confirmed_removed"]
        if row.get("previously_closed") is False
    )
    rows = []
    for row in report["sources"]:
        group = (row["city"], row.get("source"))
        status = row.get("status") or (
            "blocked"
            if row.get("stopped_on_block")
            else "deferred_source_blocked"
            if row.get("skipped")
            else "completed"
        )
        if row.get("stopped_on_block") and row.get("source"):
            event.setdefault("blocked_sources", []).append(row["source"])
        rows.append(
            {
                **row,
                "status": status,
                **{key: counter[group] for key, counter in counts.items()},
            }
        )
    event["actuality"] = rows
    (MONITORING / f"actuality-{event['run']}.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def _run_once(
    args: argparse.Namespace, should_stop: Callable[[], bool] | None
) -> tuple[bool, bool]:
    failed = False
    start = datetime.now(timezone.utc)
    run_id = start.strftime("%Y%m%dT%H%M%SZ")
    event: dict = {"run": run_id, "started_at": start.isoformat()}
    isolated = getattr(args, "city", None) == "engels"
    feed = RAW.parent / "engels-feed"
    if isolated or (args.continuous and feed.is_dir() and not args.actuality_only and not args.collect_only):
        try:
            from pipeline.engels_live.monitor import tick
            event["engels"] = tick(feed, start)
        except Exception as exc:
            # One invalid feed must never stop or slow down the other cities.
            event["engels"] = {"city": "engels", "status": "failed", "error_type": type(exc).__name__}
            logger.error("Engels feed failed: %s", type(exc).__name__)
        if (feed / "routing.sha256").is_file():
            try:
                from pipeline.engels_live.routing import route
                event["engels"].update(route(feed, RAW, start))
            except Exception as exc:
                event["engels"]["routing_error"] = type(exc).__name__
                logger.error("Engels routing failed: %s", type(exc).__name__)
        if isolated:
            event["finished_at"] = datetime.now(timezone.utc).isoformat()
            event["kind"] = "engels_feed"
            _append(event)
            return event["engels"]["status"] == "failed", bool(event["engels"].get("success"))
    link_attempts: dict[str, float] = {}
    blocked = _recent_blocks(start, link_attempts)
    browser_cleanup_failed = False
    try:
        if args.actuality_only or (should_stop is not None and should_stop()):
            pass
        elif "yandex" in blocked:
            event["collection"] = {"status": "deferred_source_blocked"}
        else:
            from parser.collection_cycle import collect_yandex_cycle

            batch = RAW / "batches" / f"yandex_{run_id}"
            event["batch"] = str(batch.relative_to(ROOT))
            logger.info("Начат сбор карточек Яндекса")
            started = monotonic()
            event["collection"] = collect_yandex_cycle(
                RAW, batch, args.collect_per_city, should_stop=should_stop, last_discovery=link_attempts
            )
            event["collection_seconds"] = round(monotonic() - started, 3)
            browser_cleanup_failed = any(row.get("link_discovery", {}).get("browser_cleanup_failed")
                                         for row in event["collection"])
            if browser_cleanup_failed:
                failed = True
            if any(row.get("captcha_stopped") for row in event["collection"]):
                event["blocked_sources"] = ["yandex"]
                blocked.add("yandex")
    except Exception as exc:
        failed = True
        event["collection"] = {"status": "failed", "error": str(exc)}
        logger.exception("Collection failed")
    if browser_cleanup_failed:
        event["actuality"] = [{"status": "deferred_browser_cleanup"}]
    elif not args.collect_only and (should_stop is None or not should_stop()):
        try:
            logger.info("Начата перепроверка актуальности")
            started = monotonic()
            _run_actuality(
                args.check_per_source,
                blocked,
                event,
                should_stop,
                only_source="yandex" if args.continuous else None,
                include_closed=not args.continuous,
                retry_unknown=args.continuous,
                city_batch_sizes=args.check_per_city,
            )
            event["actuality_seconds"] = round(monotonic() - started, 3)
        except Exception as exc:
            failed = True
            event["actuality"] = [{"status": "failed", "error": str(exc)}]
            logger.exception("Actuality check failed")
    event["finished_at"] = datetime.now(timezone.utc).isoformat()
    _append(event)
    collected = event.get("collection")
    made_progress = (
        isinstance(collected, list)
        and any(
            row.get("success") or row.get("closed_skipped") or row.get("out_of_region")
            for row in collected
        )
    ) or any(
        row.get("checked", 0) > row.get("unknown", 0)
        for row in event.get("actuality", [])
    )
    return failed, made_progress


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    sections = parser.add_mutually_exclusive_group()
    sections.add_argument("--city", choices=["engels"], help="Run the isolated, offline Engels feed")
    parser.add_argument("--continuous", action="store_true")
    parser.add_argument("--pause-seconds", type=int, default=120)
    sections.add_argument("--collect-only", action="store_true")
    sections.add_argument("--actuality-only", action="store_true")
    parser.add_argument("--collect-per-city", type=int, default=25)
    parser.add_argument("--check-per-source", type=int, default=25)
    parser.add_argument(
        "--check-per-city", type=int, nargs=3,
        metavar=("MOSCOW", "SPB", "SARATOV"),
        help="Override the check batch size in each of the three cities",
    )
    args = parser.parse_args()
    if min(args.collect_per_city, args.check_per_source, args.pause_seconds) <= 0:
        parser.error("Batch sizes and pause must be positive")
    if args.check_per_city is not None:
        if min(args.check_per_city) <= 0:
            parser.error("City check batch sizes must be positive")
        args.check_per_city = dict(zip(CHECK_CITIES, args.check_per_city, strict=True))

    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s"
    )
    MONITORING.mkdir(parents=True, exist_ok=True)
    with (MONITORING / ".run.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("GeoEstate monitoring is already running")
            return
        lock.seek(0)
        lock.truncate()
        lock.write(str(os.getpid()))
        lock.flush()

        if not args.continuous:
            failed, _ = _run_once(args, None)
            if failed:
                raise SystemExit(1)
            return

        stop_signal = None

        def request_stop(received_signal, _frame):
            nonlocal stop_signal
            stop_signal = received_signal

        def should_stop():
            return stop_signal is not None

        signal.signal(signal.SIGTERM, request_stop)
        signal.signal(signal.SIGINT, request_stop)
        logger.info("Непрерывный режим запущен")
        while not should_stop():
            failed, progressed = _run_once(args, should_stop)
            pause = (
                args.pause_seconds
                if progressed and not failed
                else max(args.pause_seconds, 900)
            )
            until = monotonic() + pause
            if not should_stop():
                logger.info("Следующий цикл через %s с", pause)
            while not should_stop() and monotonic() < until:
                sleep(min(1, max(0, until - monotonic())))
        logger.info("Непрерывный режим остановлен, прогресс сохранён")
        # The service sends SIGINT for a requested stop. launchd retries SIGTERM exits.
        if stop_signal == signal.SIGTERM:
            raise SystemExit(1)


if __name__ == "__main__":
    main()
