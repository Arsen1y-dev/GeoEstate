"""Verify saved offer pages in a standard browser."""

from __future__ import annotations

from collections.abc import Callable
from re import fullmatch
from time import sleep
from urllib.parse import urlsplit

from selenium.common.exceptions import WebDriverException

from parser.actuality_checker import (
    _CAPTCHA_HTML_MARKERS,
    _YANDEX_CLOSED_MARKERS,
    _extract_price_from_html,
    _price_from_json_ld,
    _safe_float,
    extract_offer_key,
)
from parser.details_collector import _is_captcha_or_block

_HOSTS = {"yandex": "realty.yandex.ru", "avito": "avito.ru", "cian": "cian.ru"}


def _is_source_url(url: str, source: str) -> bool:
    parts = urlsplit(url)
    host = parts.hostname or ""
    domain = _HOSTS.get(source)
    return bool(
        domain
        and parts.scheme == "https"
        and (host == domain or host.endswith(f".{domain}"))
    )


def check_offer_page(
    driver, record: dict, delay: float = 3.0, after_load: Callable | None = None
) -> dict:
    source = record.get("source", "")
    url = record.get("url") or ""
    unknown = {"status": "unknown", "price": None, "check_method": "browser"}
    if not _is_source_url(url, source):
        return {**unknown, "message": "Ссылка не соответствует источнику"}
    sleep(delay)
    try:
        driver.get(url)
        if after_load:
            after_load(driver)
        document = driver.execute_script(
            """return {
              status: performance.getEntriesByType('navigation')[0]?.responseStatus,
              preview: ((document.body && document.body.innerText) || '').slice(0, 1600),
              jsonLd: Array.from(document.querySelectorAll('script[type="application/ld+json"]'),
                script => script.textContent || ''),
            };"""
        )
        current_url = driver.current_url
        title = driver.title
    except WebDriverException:
        return {**unknown, "message": "Страница не загрузилась в браузере"}

    status = document.get("status")
    preview = f"{title}\n{document.get('preview', '')}".casefold()
    probe = {**unknown, "http_status": status}
    if (
        status in {401, 403, 429}
        or _is_captcha_or_block(driver, source)
        or any(marker in preview for marker in _CAPTCHA_HTML_MARKERS)
    ):
        return {**probe, "captcha": True, "message": "Площадка ограничила доступ"}
    if not _is_source_url(current_url, source):
        return {**probe, "message": "Страница перенаправлена за пределы источника"}
    if status in {404, 410} or any(
        marker in preview for marker in _YANDEX_CLOSED_MARKERS
    ):
        return {
            **probe,
            "status": "closed",
            "message": "Карточка снята или отсутствует",
        }
    if source == "yandex" and status == 200:
        original = urlsplit(url)
        destination = urlsplit(current_url)
        if (
            original.hostname == destination.hostname == "realty.yandex.ru"
            and fullmatch(r"/offer/\d+/?", original.path)
            and fullmatch(r"/[^/]+/kupit/kvartira(?:/[^/]+)*/?", destination.path)
        ):
            return {**probe, "status": "closed", "message": "Карточка недоступна: Яндекс перенаправил в каталог квартир"}
    if status not in {None, 0, 200} or extract_offer_key(
        current_url
    ) != extract_offer_key(url):
        return {**probe, "message": "Исходная карточка не открылась"}

    # Price priority stays JSON-LD first. Most cards need no full HTML transfer
    # or second DOM parser; malformed/absent structured data retains its fallback.
    price = _price_from_json_ld(document.get("jsonLd") or ())
    if price is None:
        price = _extract_price_from_html(driver.page_source)
    if price is None and source == "cian":
        from parser.extractors.cian import CianExtractor

        data = CianExtractor(str(record.get("city") or ""), 0, 0).extract_offer_data(
            driver
        )
        offer = data.get("offer") or {}
        price = _safe_float(
            offer.get("priceTotalRur")
            or offer.get("priceTotal")
            or (offer.get("bargainTerms") or {}).get("price")
        )
    if price is None or price <= 100_000:
        return {**probe, "message": "Текущая цена не подтверждена"}
    return {
        **probe,
        "status": "active",
        "price": price,
        "message": "Текущая цена подтверждена",
    }
