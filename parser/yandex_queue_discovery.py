"""One bounded, consented Yandex-link sweep for the existing monitoring worker."""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import stat
from datetime import datetime, timezone
from pathlib import Path
from re import fullmatch
from tempfile import NamedTemporaryFile
from time import sleep
from urllib.parse import urlsplit


HOST = "realty.yandex.ru"
QUEUE = "yandex_monitoring_links.txt"
MAX_NEW = 24
# Exact citywide DATE_DESC catalog routes from parser.segments_generator.
CITIES = {"moscow": "moskva", "spb": "sankt-peterburg", "saratov": "saratov"}
BLOCKED_STATUSES = {401, 403, 429}
BLOCK_TEXT = (
    "подтвердите, что запросы",
    "доступ ограничен",
    "вы не робот",
    "проверка безопасности",
    "captcha",
)
DOCUMENT = """const cards = [...document.querySelectorAll(':is(main, [role=main]) li[class*="OffersSerpItem"]')];
const groups = new Map();
for (const card of cards) {
  if (card.closest('aside, nav, [role=complementary], header, footer')) continue;
  const list = card.closest('ul, ol');
  if (!list) continue;
  if (!groups.has(list)) groups.set(list, []);
  groups.get(list).push(card);
}
const lists = [...groups.values()].sort((a,b) => b.length-a.length);
const results = lists.length > 1 && lists[0].length === lists[1].length ? [] : lists[0] || [];
return {
  status: performance.getEntriesByType('navigation')[0]?.responseStatus,
  preview: (document.body?.innerText || '').slice(0, 1600),
  main_count: document.querySelectorAll('main, [role=main]').length,
  result_cards: cards.length,
  result_groups: groups.size,
  paths: results.flatMap(card => [...card.querySelectorAll('a[href]')].flatMap(a => {
      try { return [new URL(a.href)]; } catch { return []; }
    }))
    .filter(u => u.origin === location.origin)
    .map(u => u.pathname)
};"""


def _catalog(city: str) -> str:
    return f"https://{HOST}/{CITIES[city]}/kupit/kvartira/?sort=DATE_DESC"


def _offer_id(path: str) -> str | None:
    match = fullmatch(r"/offer/([0-9]{1,32})/?", path)
    return match[1] if match else None


def _queue_keys(lines: bytes) -> set[str]:
    keys = set()
    for line in lines.decode("utf-8").splitlines():
        try:
            parts = urlsplit(line.strip())
        except ValueError:
            continue
        if parts.scheme == "https" and parts.netloc == HOST and (offer := _offer_id(parts.path)):
            keys.add(f"yandex:{offer}")
    return keys


def _read(path: Path) -> bytes:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return b""


def _publish(path: Path, previous: bytes, added: list[str]) -> None:
    if not added:
        return
    # Keep the original contents and ordering; never truncate a reader's queue.
    current = path.stat() if path.exists() else None
    mode = stat.S_IMODE(current.st_mode) if current else 0o664
    group = current.st_gid if current else path.parent.stat().st_gid
    prefix = b"\n" if previous and not previous.endswith(b"\n") else b""
    with NamedTemporaryFile(dir=path.parent, prefix=f".{path.name}.", delete=False) as tmp:
        name = Path(tmp.name)
        try:
            if os.fstat(tmp.fileno()).st_gid != group:
                os.fchown(tmp.fileno(), -1, group)
            os.fchmod(tmp.fileno(), mode)
            tmp.write(previous)
            tmp.write(prefix)
            tmp.write("".join(f"{link}\n" for link in added).encode("ascii"))
            tmp.flush()
            os.fsync(tmp.fileno())
            tmp.close()
            if _read(path) != previous:
                raise RuntimeError("Discovery queue changed without the city lock")
            os.replace(name, path)
        finally:
            name.unlink(missing_ok=True)


def _discover(driver, raw: Path, city: str, limit: int, archived_keys, should_stop=None) -> dict:
    city_dir = raw / city
    result = {"city": city, "new": 0, "duplicates": 0, "found": 0, "deferred": 0, "rejected": 0}
    if not city_dir.is_dir():
        return {**result, "status": "missing_city"}
    with (city_dir / ".collector.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {**result, "status": "locked"}

        if should_stop and should_stop():
            return {**result, "status": "stopped"}
        expected = _catalog(city)
        driver.get(expected)
        actual_url = driver.current_url
        location = urlsplit(actual_url)
        host = location.hostname or ""
        if ((host == "yandex.ru" or host.endswith(".yandex.ru"))
                and any(token in location.path.casefold() for token in ("showcaptcha", "smartcaptcha", "/blocked"))):
            return {**result, "status": "blocked"}
        if location.scheme != "https" or location.netloc != HOST:
            # Browser redirects do not grant permission to inspect another origin.
            return {**result, "status": "unavailable"}
        if any(token in actual_url.casefold() for token in ("captcha", "/blocked")):
            return {**result, "status": "blocked"}
        document = driver.execute_script(DOCUMENT)
        if not isinstance(document, dict):
            return {**result, "status": "unavailable"}
        status = document.get("status")
        preview = f"{driver.title}\n{document.get('preview', '')}".casefold()
        if (
            status in BLOCKED_STATUSES
            or any(marker in preview for marker in BLOCK_TEXT)
        ):
            return {**result, "status": "blocked", "http_status": status}
        if isinstance(status, int) and status >= 500:
            return {**result, "status": "temporary_error", "http_status": status}
        if (
            status != 200 or location.path.rstrip("/") != urlsplit(expected).path.rstrip("/")
            or location.query != "sort=DATE_DESC"
            or not isinstance(document.get("paths"), list)
        ):
            return {**result, "status": "unavailable", "http_status": status}

        offers = [
            offer for path in document["paths"] if isinstance(path, str) and (offer := _offer_id(path))
        ]
        result["rejected"] = len(document["paths"]) - len(offers)
        if not offers:
            layout = {key: document[key] for key in ("main_count", "result_cards", "result_groups")
                      if isinstance(document.get(key), int)}
            return {**result, "status": "no_confirmed_cards", "http_status": status, "layout_counts": layout}
        if should_stop and should_stop():
            return {**result, "status": "stopped"}
        queue = city_dir / QUEUE
        previous = _read(queue)
        seen = _queue_keys(previous) | _queue_keys(_read(city_dir / "yandex_links.txt"))
        seen.update(archived_keys(raw, city))
        added = []
        for offer in offers:
            result["found"] += 1
            key = f"yandex:{offer}"
            if key in seen:
                result["duplicates"] += 1
                continue
            seen.add(key)
            if len(added) == limit:
                result["deferred"] += 1
                continue
            added.append(f"https://{HOST}/offer/{offer}/")
        if should_stop and should_stop():
            return {**result, "status": "stopped"}
        _publish(queue, previous, added)
        return {**result, "status": "ok", "new": len(added), "geography": "pending_detail_check"}


def _sweep(driver, raw: Path, limit: int, archived_keys) -> list[dict]:
    from selenium.common.exceptions import WebDriverException
    from parser.run_monitoring import INTERACTIVE_CHECK_INTERVAL

    results = []
    for city in CITIES:
        if results and results[-1]["status"] in {"blocked", "unavailable", "temporary_error", "failed", "deferred_source"}:
            results.append({"city": city, "status": "deferred_source", "new": 0})
            continue
        if results:
            sleep(INTERACTIVE_CHECK_INTERVAL)
        attempted_at = datetime.now(timezone.utc).isoformat()
        try:
            row = _discover(driver, raw, city, limit, archived_keys)
        except (RuntimeError, ValueError, OSError, WebDriverException) as exc:
            row = {"city": city, "status": "failed", "error_type": type(exc).__name__, "new": 0}
        results.append({**row, "attempted_at": attempted_at})
    return results


def _profile_locked() -> bool:
    profile = os.environ.get("GEOESTATE_BROWSER_PROFILE")
    if not profile or not os.environ.get("DISPLAY"):
        return False
    try:
        # monitoring-browser.sh carries the locked profile descriptor into exec.
        descriptor = os.fstat(9)
        expected = (Path(profile) / ".geoestate.lock").stat()
        if (descriptor.st_dev, descriptor.st_ino) != (expected.st_dev, expected.st_ino):
            return False
        fcntl.flock(9, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return False
    return True


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true", help="Show the plan offline; no files are created")
    mode.add_argument("--apply", action="store_true", help="Run once via the normal monitoring container entrypoint")
    parser.add_argument("--max-new-per-city", type=int, default=MAX_NEW)
    args = parser.parse_args()
    if not 1 <= args.max_new_per_city <= MAX_NEW:
        parser.error(f"--max-new-per-city must be between 1 and {MAX_NEW}")
    if args.dry_run:
        for city in CITIES:
            print(json.dumps({"city": city, "catalog": _catalog(city), "queue": QUEUE, "max_new": args.max_new_per_city,
                "catalog_pages": 1, "status": "plan_no_network"}))
        return 0
    from parser.run_monitoring import MONITORING, RAW, _append, _recent_blocks

    if not _profile_locked() or not MONITORING.is_dir():
        print('{"status":"requires_exclusive_monitoring_profile"}')
        return 2

    from selenium.common.exceptions import WebDriverException
    from parser.chrome_driver import resolve_chromedriver_path
    from parser.collection_cycle import _saved_keys, create_standard_driver

    if not (driver_path := resolve_chromedriver_path()) or not os.access(driver_path, os.X_OK):
        print('{"status":"missing_installed_browser_driver"}')
        return 2

    with (MONITORING / ".run.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print('{"status":"monitoring_already_running"}')
            return 2
        start = datetime.now(timezone.utc)
        results = None
        cleanup_error = False
        try:
            if "yandex" in _recent_blocks(start):
                print('{"status":"deferred_source_blocked"}')
                return 2
            with create_standard_driver() as driver:
                results = _sweep(driver, RAW, args.max_new_per_city, _saved_keys)
        except (OSError, RuntimeError, ValueError, WebDriverException) as exc:
            if results is None:
                print(json.dumps({"status": "failed", "error_type": type(exc).__name__}))
                return 2
            # A failed browser shutdown must not discard an already observed block.
            cleanup_error = True
        blocked = any(row["status"] == "blocked" for row in results)
        event = {"kind": "link_discovery", "run": start.strftime("links_%Y%m%dT%H%M%SZ"), "started_at": start.isoformat(),
                 "finished_at": datetime.now(timezone.utc).isoformat(), "discovery": results}
        if blocked:
            event["blocked_sources"] = ["yandex"]
        if cleanup_error:
            event["browser_cleanup_failed"] = True
        _append(event)
    return 0 if not cleanup_error and all(row["status"] == "ok" for row in results) else 2


if __name__ == "__main__":
    raise SystemExit(main())
