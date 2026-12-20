"""Collect a bounded batch of new Yandex cards from the city queues."""

from __future__ import annotations

import logging
import json
import os
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timezone
from functools import lru_cache
from itertools import chain
from pathlib import Path
from re import fullmatch
from time import monotonic, sleep, time
from types import SimpleNamespace
from urllib.parse import urlsplit

from parser.config import CITIES_CONFIG, CityConfig, ParserSettings
from parser.monitoring_index import Stamp, city_files, stamp
from parser.details_collector import (
    DetailsCollector,
    _is_captcha_or_block,
    extract_offer_key,
)

from parser.yandex_queue_discovery import MAX_NEW, QUEUE as DISCOVERY_FILE, _discover

_queue_attempts: dict[str, float] = {}
MIN_REFILL_SECONDS = 3600
logger = logging.getLogger(__name__)


def interactive_browser() -> bool:
    return bool(os.environ.get("GEOESTATE_BROWSER_PROFILE"))


def wait_for_yandex_captcha(driver, should_stop: Callable[[], bool] | None = None) -> None:
    if not interactive_browser() or not _is_captcha_or_block(driver, "yandex"):
        return
    logger.warning("Яндекс запросил ручную проверку. Откройте окно Chromium на VPS.")
    until = monotonic() + 300
    while monotonic() < until and not (should_stop and should_stop()):
        if not _is_captcha_or_block(driver, "yandex"):
            return
        sleep(2)


def _saved_keys(raw_dir: Path, city: str) -> set[str]:
    keys: set[str] = set()
    if city == "saratov":
        from parser.city_scope import engels_keys
        keys.update(f"{src}:{oid}" for src, oid in engels_keys(raw_dir))
    directories = [raw_dir / city, *(raw_dir / "batches").glob(f"*/{city}")]
    for indexed in city_files(raw_dir, city, directories).values():
        keys.update(indexed.seen)
    names = (
        "details_closed_skipped.jsonl",
        "details_out_of_region.jsonl",
    )
    for path in (directory / name for directory in directories for name in names):
        try:
            stat = path.stat()
        except FileNotFoundError:
            continue
        keys.update(
            _saved_file_keys(path, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
        )
    return keys


@lru_cache(maxsize=8192)
def _saved_file_keys(
    path: Path, inode: int, size: int, modified_ns: int, changed_ns: int
) -> frozenset[str]:
    """Reuse the parsed keys while a canonical or archived file is unchanged."""
    keys = set()
    try:
        with path.open(encoding="utf-8") as file:
            for line in file:
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(row, dict):
                    continue
                if row.get("offer_id") and row.get("source") == "yandex":
                    keys.add(f"yandex:{row['offer_id']}")
                elif row.get("url"):
                    keys.add(extract_offer_key(str(row["url"])))
    except FileNotFoundError:
        pass
    return frozenset(keys)


@lru_cache(maxsize=8)
def _queue_rows(queue: Path, version: Stamp) -> tuple[tuple[str, str], ...]:
    # Queue order matters: discovery links must precede original links.
    rows: dict[str, str] = {}
    for line in queue.read_text(encoding="utf-8").splitlines():
        url = line.strip()
        parts = urlsplit(url)
        if (
            parts.scheme != "https"
            or parts.netloc != "realty.yandex.ru"
            or not fullmatch(r"/offer/\d+/?", parts.path)
        ):
            continue
        rows.setdefault(extract_offer_key(url), url)
    if stamp(queue.stat()) != version:
        raise RuntimeError(f"Queue changed while reading: {queue}")
    return tuple(rows.items())


def _prepare_city(raw_dir: Path, output: Path, city: str, limit: int) -> int:
    seen = _saved_keys(raw_dir, city)
    city_dir = raw_dir / city
    queues = (city_dir / DISCOVERY_FILE, city_dir / "yandex_links.txt")
    selected = []
    pending = 0
    for key, url in chain.from_iterable(
        _queue_rows(queue, stamp(queue.stat())) for queue in queues if queue.is_file()
    ):
        if key in seen:
            continue
        seen.add(key)
        pending += 1
        if len(selected) < limit:
            selected.append(url)
    output.mkdir(parents=True, exist_ok=True)
    (output / "yandex_links.txt").write_text(
        "".join(f"{url}\n" for url in selected), encoding="utf-8"
    )
    return pending


def create_standard_driver():
    from selenium import webdriver
    from selenium.webdriver.chrome.service import Service
    from webdriver_manager.chrome import ChromeDriverManager
    from parser.chrome_driver import resolve_chrome_binary, resolve_chromedriver_path

    options = webdriver.ChromeOptions()
    if binary := resolve_chrome_binary():
        options.binary_location = binary
    if Path("/.dockerenv").is_file():
        options.add_argument("--no-sandbox")
    if profile := os.environ.get("GEOESTATE_BROWSER_PROFILE"):
        options.add_argument(f"--user-data-dir={profile}")
        options.add_argument("--window-size=1280,800")
    else:
        options.add_argument("--headless=new")
    options.page_load_strategy = "eager"
    executable = resolve_chromedriver_path() or ChromeDriverManager().install()
    driver = webdriver.Chrome(service=Service(executable), options=options)
    driver.set_page_load_timeout(30)
    return driver


def _refill_interval() -> int:
    try:
        return max(MIN_REFILL_SECONDS, int(os.environ.get("GEOESTATE_LINK_REFILL_SECONDS", "")))
    except ValueError:
        return MIN_REFILL_SECONDS


def _refresh_queue(
    city: CityConfig, queue: Path, should_stop: Callable[[], bool] | None = None
) -> dict:
    """One bounded discovery page; neither retries nor removes existing entries."""
    from selenium.common.exceptions import WebDriverException
    from parser.run_monitoring import INTERACTIVE_CHECK_INTERVAL

    attempt = _queue_attempts[city.slug] = time()
    result = None
    try:
        with create_standard_driver() as driver:
            sleep(INTERACTIVE_CHECK_INTERVAL)
            result = _discover(driver, queue.parent.parent, city.slug, MAX_NEW, _saved_keys, should_stop)
    except (OSError, RuntimeError, ValueError, WebDriverException) as exc:
        # Keep a verified block if closing the browser was unsuccessful.
        if result is None:
            result = {"city": city.slug, "status": "temporary_error", "new": 0, "error_type": type(exc).__name__}
        else:
            result["browser_cleanup_failed"] = True
    outcome = {**result, "attempted_at": datetime.fromtimestamp(attempt, timezone.utc).isoformat()}
    logger.info("Каталог Яндекса: %s", json.dumps(outcome, ensure_ascii=False))
    return outcome


class _ScheduledCollector(DetailsCollector):
    def _create_session_driver(self):
        return create_standard_driver()

    def _handle_captcha_if_needed(self, driver, source, url):
        status = driver.execute_script(
            "return performance.getEntriesByType('navigation')[0]?.responseStatus;"
        )
        if status in {401, 403, 429}:
            return True, False
        return super()._handle_captcha_if_needed(driver, source, url)


def collect_yandex_cycle(
    raw_dir: Path,
    batch_dir: Path,
    limit: int = 25,
    should_stop: Callable[[], bool] | None = None,
    last_discovery: dict[str, float] | None = None,
) -> list[dict]:
    results = []
    blocked = False
    latest = last_discovery or {}
    interval = _refill_interval()
    for city, config in CITIES_CONFIG.items():
        if should_stop is not None and should_stop():
            break
        result = {"city": city, "source": "yandex"}
        if blocked:
            results.append({**result, "status": "deferred_source_blocked"})
            continue
        pending = _prepare_city(raw_dir, batch_dir / city, city, limit)
        discovery = raw_dir / city / DISCOVERY_FILE
        try:
            last_success = discovery.stat().st_mtime
        except FileNotFoundError:
            last_success = 0
        if (
            pending <= min(MAX_NEW, limit * 2)
            and should_stop is not None
            and not should_stop()
            and time() - max(_queue_attempts.get(city, 0), latest.get(city, 0), last_success) >= interval
        ):
            outcome = _refresh_queue(config, discovery, should_stop)
            result["link_discovery"] = outcome
            if outcome["status"] == "blocked":
                results.append({**result, "status": "blocked", "captcha_stopped": True})
                blocked = True
                continue
            if outcome.get("browser_cleanup_failed"):
                results.append({**result, "status": "browser_cleanup_failed"})
                break
            if outcome["new"]:
                pending = _prepare_city(raw_dir, batch_dir / city, city, limit)
        result["pending_before"] = pending
        if not pending:
            results.append({**result, "status": "empty_queue"})
            continue
        if should_stop is not None and should_stop():
            break
        collector = _ScheduledCollector(
            replace(config, output_dir=batch_dir / city),
            settings=ParserSettings(headless=not interactive_browser()),
            source_filter="yandex",
        )
        collector.notifier = SimpleNamespace(
            notify_captcha=lambda **_: None,
            notify_captcha_resolved=lambda *_: None,
            notify_finished=lambda *_: None,
        )
        counts = collector.collect(
            limit=limit, recycle_every=3 if interactive_browser() else 150,
            skip_if_locked=True, should_stop=should_stop,
        )
        if should_stop is not None and should_stop():
            counts["status"] = "stopped"
        results.append({**result, **counts})
        blocked = bool(counts.get("captcha_stopped"))
    return results
