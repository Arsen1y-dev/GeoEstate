"""
Экстрактор детальных данных объявлений Авито (avito.ru).
Интегрирует window.__staticRouterHydrationData (buyerItem), Schema.org JSON-LD
и DOM-блоки параметров ('О квартире', 'О доме', особенности realtyUSP).
Обеспечивает корректную обработку лифтов ('нет' -> False), метро из geo.references,
планировок, числа фото, просмотров, ипотеки и продажи доли.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any, Dict, List, Optional, Set, Tuple

from selenium.webdriver.common.by import By

from parser.extractors.base import BaseExtractor
from parser.schema import RealEstateOffer

logger = logging.getLogger("AvitoExtractor")

AVITO_RELOAD_MAX_RETRIES: int = 5
AVITO_RELOAD_DELAY_SEC: float = 3.0

AVITO_SESSION_FATAL_MARKERS: Tuple[str, ...] = (
    "no such window",
    "invalid session id",
    "target window already closed",
)

AVITO_CAPTCHA_BODY_MARKERS: Tuple[str, ...] = (
    "доступ ограничен",
    "подтвердите, что вы не робот",
    "проверка безопасности",
    "qrator",
)

AVITO_HARD_ERROR_MARKERS: Tuple[str, ...] = (
    "страница не загрузилась из-за проблем с",
    "страница не загрузилась",
    "не удается получить доступ к сайту",
    "не удаётся получить доступ к сайту",
    "нет подключения к интернету",
    "сайт не позволяет установить соединение",
    "превышено время ожидания",
    "this site can't be reached",
    "this site can’t be reached",
    "page isn't working",
    "page isn’t working",
    "err_connection",
    "err_timed_out",
    "err_empty_response",
    "err_name_not_resolved",
    "err_http2",
    "err_network",
    "err_ssl",
    "технические работы",
    "500 internal server error",
    "502 bad gateway",
    "503 service",
    "504 gateway",
    "bad gateway",
    "service unavailable",
    "gateway time-out",
    "gateway timeout",
)

AVITO_SOFT_ERROR_MARKERS: Tuple[str, ...] = (
    "что-то пошло не так",
    "попробуйте обновить страницу",
    "не удалось загрузить",
    "ошибка загрузки",
)

AVITO_EMPTY_LISTING_MARKERS: Tuple[str, ...] = (
    "ничего не найдено",
    "объявлений не найдено",
    "по вашему запросу ничего",
    "нет подходящих объявлений",
)

_AVITO_DOM_PROBE_JS = """
const body = document.body;
const bodyText = body ? (body.innerText || '') : '';
const h1 = document.querySelector('h1');
const h = window.__staticRouterHydrationData;
let buyerItem = window.__initialData__ || null;
if (!buyerItem && h && h.loaderData) {
    for (const v of Object.values(h.loaderData)) {
        if (v && v.buyerItem) {
            buyerItem = v.buyerItem;
            break;
        }
    }
}
const buyerItemId = (buyerItem && buyerItem.item && buyerItem.item.id != null)
    ? String(buyerItem.item.id)
    : '';
return {
    readyState: document.readyState || '',
    bodyHead: bodyText.slice(0, 1500),
    bodyLen: bodyText.trim().length,
    hasH1: !!h1,
    h1Text: h1 ? (h1.innerText || '') : '',
    hasBuyerItem: !!buyerItem,
    buyerItemId: buyerItemId,
    hasParams: !!document.querySelector(
        "[data-marker*='item-view/item-params'], [data-marker*='item-properties'], [data-marker*='house-params']"
    ),
    hasListingItems: !!document.querySelector(
        "[data-marker='item'], [data-marker='item-title'], [data-marker='catalog-serp']"
    ),
    hasEmptyListing: !!document.querySelector(
        "[data-marker='empty-search'], [data-marker='no-results']"
    ),
};
"""


def _extract_avito_offer_id(url: str) -> Optional[str]:
    """Извлекает числовой ID объявления из URL Авито."""
    m = re.search(r"_(\d{6,})(?:\?|$)", url) or re.search(r"/(\d{6,})(?:\?|$)", url)
    return m.group(1) if m else None


def is_fatal_driver_error(exc: Exception) -> bool:
    """Возвращает True, если закрылось окно/сессия Chrome и перезагрузка страницы бессмысленна."""
    msg = str(exc).lower()
    return any(marker in msg for marker in AVITO_SESSION_FATAL_MARKERS)


def is_avito_404_page(title_low: str, h1_low: str) -> bool:
    """Определяет явную страницу 404 / удалённого объявления Авито."""
    return (
        "404" in title_low
        or "страница не найдена" in title_low
        or "объявление не посмотреть" in h1_low
    )


def diagnose_avito_page_load(
    driver,
    expected_url: str,
    *,
    is_offer_page: bool = True,
) -> Optional[str]:
    """
    Диагностирует неполную или некорректную загрузку страницы Авито.
    Возвращает None, если страница загружена корректно (либо является капчей/404,
    которые обрабатываются отдельно), иначе возвращает код причины сбоя.
    """
    try:
        curr_url = (driver.current_url or "").strip().lower()
        title_low = (driver.title or "").strip().lower()
    except Exception as exc:
        if is_fatal_driver_error(exc):
            raise
        return "driver_state_error"

    if (
        not curr_url
        or curr_url.startswith(("chrome-error://", "about:blank", "data:"))
        or "avito.ru" not in curr_url
    ):
        return "invalid_or_error_url"

    if "blocked" in curr_url or "firewall" in title_low or "доступ ограничен" in title_low:
        return None

    try:
        probe = driver.execute_script(_AVITO_DOM_PROBE_JS)
    except Exception as exc:
        if is_fatal_driver_error(exc):
            raise
        return "dom_probe_error"

    if not isinstance(probe, dict):
        return "dom_probe_empty"

    ready_state = str(probe.get("readyState") or "").lower()
    body_head = str(probe.get("bodyHead") or "").lower()
    body_len = int(probe.get("bodyLen") or 0)
    has_h1 = bool(probe.get("hasH1"))
    h1_low = str(probe.get("h1Text") or "").strip().lower()
    has_buyer_item = bool(probe.get("hasBuyerItem"))
    buyer_item_id = str(probe.get("buyerItemId") or "").strip()
    has_params = bool(probe.get("hasParams"))
    has_listing_items = bool(probe.get("hasListingItems"))
    has_empty_listing = bool(probe.get("hasEmptyListing"))

    if any(m in body_head for m in AVITO_CAPTCHA_BODY_MARKERS):
        return None

    if is_offer_page and is_avito_404_page(title_low, h1_low):
        return None

    hard_haystack = f"{title_low}\n{body_head}"
    if any(m in hard_haystack for m in AVITO_HARD_ERROR_MARKERS):
        return "page_error_marker"

    has_main_content = (has_buyer_item or has_params) if is_offer_page else has_listing_items
    soft_haystack = f"{title_low}\n{h1_low}" if has_main_content else hard_haystack
    if any(m in soft_haystack for m in AVITO_SOFT_ERROR_MARKERS):
        return "page_error_marker"

    if ready_state == "loading" and not has_main_content:
        return "document_still_loading"

    if body_len < 40 and not has_buyer_item:
        return "empty_body"

    if is_offer_page:
        offer_id = _extract_avito_offer_id(expected_url)
        if offer_id and offer_id not in curr_url:
            return "unexpected_redirect"
        if offer_id and buyer_item_id and buyer_item_id != offer_id:
            return "mismatched_offer_id"
        if not has_buyer_item and not has_params and not has_h1:
            return "missing_offer_content"
    else:
        if "/kvartiry" not in curr_url:
            return "unexpected_redirect"
        is_explicit_empty = has_empty_listing or any(m in body_head for m in AVITO_EMPTY_LISTING_MARKERS)
        if not has_listing_items and not is_explicit_empty:
            return "missing_listing_content"

    return None


def diagnose_avito_offer_incomplete(offer: RealEstateOffer) -> Optional[str]:
    """
    Проверяет наличие базовых полей в извлечённой карточке Авито
    (характеристики, заголовок, цена, общая площадь).
    """
    if offer.page_specs_count == 0:
        return "no_specs"
    if not (offer.title or "").strip():
        return "no_title"
    if offer.price is None:
        return "no_price"
    if offer.area_total is None:
        return "no_area"
    return None


def is_avito_empty_listing_page(driver) -> bool:
    """Возвращает True, если выдача Авито явно сообщает об отсутствии объявлений."""
    try:
        probe = driver.execute_script(_AVITO_DOM_PROBE_JS)
        if not isinstance(probe, dict):
            return False
        if probe.get("hasEmptyListing"):
            return True
        body_head = str(probe.get("bodyHead") or "").lower()
        return any(m in body_head for m in AVITO_EMPTY_LISTING_MARKERS)
    except Exception:
        return False


def reload_avito_page(
    driver,
    expected_url: str,
    *,
    is_offer_page: bool = True,
    force_get: bool = False,
) -> None:
    """
    Перезагружает страницу Авито:
    - driver.refresh(), если браузер остался на ожидаемой странице avito.ru;
    - driver.get(expected_url), если случился сбой, страница ошибки браузера или редирект не туда.
    """
    use_refresh = False
    if not force_get:
        try:
            curr_url = (driver.current_url or "").strip().lower()
            if "avito.ru" in curr_url and not curr_url.startswith(("chrome-error://", "about:blank", "data:")):
                if is_offer_page:
                    offer_id = _extract_avito_offer_id(expected_url)
                    use_refresh = bool(offer_id and offer_id in curr_url)
                else:
                    use_refresh = "/kvartiry" in curr_url
        except Exception:
            use_refresh = False

    if use_refresh:
        driver.refresh()
    else:
        driver.get(expected_url)


class AvitoExtractor(BaseExtractor):
    """Экстрактор для карточек объявлений Авито."""

    def extract_hydration_buyer_item(self, driver) -> Dict[str, Any]:
        """
        Извлекает объект buyerItem из window.__staticRouterHydrationData
        (или устаревшего window.__initialData__).
        """
        try:
            res = driver.execute_script("""
                const h = window.__staticRouterHydrationData;
                if (h && h.loaderData) {
                    for (const v of Object.values(h.loaderData)) {
                        if (v && v.buyerItem) return v.buyerItem;
                    }
                }
                if (window.__initialData__) return window.__initialData__;
                return null;
            """)
            if isinstance(res, dict):
                return res
        except Exception as e:
            logger.debug(f"Ошибка чтения __staticRouterHydrationData на Авито: {e}")
        return {}

    def extract_dom_params(self, driver) -> Dict[str, str]:
        """Резервное извлечение параметров из DOM блоков Авито."""
        raw_specs: Dict[str, str] = {}
        try:
            items = driver.find_elements(
                By.XPATH,
                "//ul[contains(@data-marker, 'item-properties')]//li | "
                "//div[contains(@class, 'params-item')] | "
                "//li[contains(@class, 'params-paramsList-item')] | "
                "//div[contains(@data-marker, 'item-view/item-params')]//li | "
                "//div[contains(@data-marker, 'house-params')]//li",
            )
            for it in items:
                txt = self.clean_text(it.text)
                if not txt:
                    continue
                if ":" in txt:
                    parts = txt.split(":", 1)
                    lbl = self.clean_text(parts[0]).lower()
                    val = self.clean_text(parts[1])
                    if lbl and val and lbl != "стоимость ремонта":
                        raw_specs[lbl] = val
                elif "\n" in it.text:
                    parts = [self.clean_text(p) for p in it.text.split("\n") if self.clean_text(p)]
                    if len(parts) >= 2:
                        lbl = parts[0].lower()
                        val = parts[1]
                        if lbl and val and lbl != "стоимость ремонта":
                            raw_specs[lbl] = val
        except Exception:
            pass
        return raw_specs

    def extract_json_ld(self, driver) -> Dict[str, Any]:
        """Парсит Schema.org JSON-LD на Авито."""
        data_out: Dict[str, Any] = {}
        try:
            scripts = driver.find_elements(By.XPATH, "//script[@type='application/ld+json']")
            for sc in scripts:
                raw = sc.get_attribute("innerHTML") or sc.get_attribute("textContent")
                if not raw:
                    continue
                try:
                    data = json.loads(raw.strip())
                except Exception:
                    continue

                nodes: List[Dict[str, Any]] = []
                if isinstance(data, list):
                    nodes.extend(data)
                elif isinstance(data, dict):
                    if "@graph" in data and isinstance(data["@graph"], list):
                        nodes.extend(data["@graph"])
                    nodes.append(data)

                for node in nodes:
                    if not isinstance(node, dict):
                        continue
                    if "description" in node and not data_out.get("description"):
                        data_out["description"] = self.clean_text(node["description"])
                    if "name" in node and not data_out.get("title"):
                        data_out["title"] = self.clean_text(node["name"])

                    offer = node.get("offers") or node.get("offer")
                    if isinstance(offer, list) and offer:
                        offer = offer[0]
                    if isinstance(offer, dict) and "price" in offer and not data_out.get("price"):
                        p = self.parse_float(offer["price"])
                        if p:
                            data_out["price"] = p
                    elif node.get("@type") == "Offer" and "price" in node and not data_out.get("price"):
                        p = self.parse_float(node["price"])
                        if p:
                            data_out["price"] = p

                    geo = node.get("geo")
                    if isinstance(geo, dict) and not data_out.get("latitude"):
                        lat = self.parse_float(geo.get("latitude"))
                        lon = self.parse_float(geo.get("longitude"))
                        if lat and lon:
                            data_out["latitude"] = lat
                            data_out["longitude"] = lon

                    addr = node.get("address")
                    if isinstance(addr, dict) and not data_out.get("address"):
                        data_out["address"] = self.clean_text(addr.get("streetAddress", ""))
        except Exception:
            pass
        return data_out

    @staticmethod
    def _parse_metro_time(time_text: str) -> Optional[int]:
        """Парсит '6–10 мин.' -> 8, '10 мин.' -> 10, 'от 5 мин.' -> 5."""
        if not time_text:
            return None
        m_range = re.search(r"(\d+)\s*[–-]\s*(\d+)", time_text)
        if m_range:
            return round((int(m_range.group(1)) + int(m_range.group(2))) / 2)
        m_single = re.search(r"(\d+)", time_text)
        return int(m_single.group(1)) if m_single else None

    def extract_metro_from_refs(self, refs: List[Dict[str, Any]]) -> Tuple[Optional[str], Optional[int], Optional[str]]:
        """Извлекает ближайшую станцию метро из item.geo.references (отсеивая районы вида 'р-н ...')."""
        if not refs or not isinstance(refs, list):
            return None, None, None
        for ref in refs:
            if not isinstance(ref, dict):
                continue
            station = self.clean_text(ref.get("content", ""))
            st_low = station.lower()
            if not station or st_low.startswith(("р-н ", "район ", "округ ", "г.о. ", "мкр ", "микрорайон ")):
                continue
            after_icon = ref.get("afterWithIcon") or {}
            time_str = self.clean_text(after_icon.get("text", "") or ref.get("after", ""))
            # Станция метро обычно имеет ветку (colors) или время в пути; без них пропускаем гео-ориентиры
            if not ref.get("colors") and not time_str:
                continue
            time_min = self._parse_metro_time(time_str)
            icon_name = (after_icon.get("iconName") or "").lower()
            if "walk" in icon_name or "пеш" in time_str.lower():
                transport = "пешком"
            elif icon_name or "трансп" in time_str.lower() or "авто" in time_str.lower():
                transport = "транспорт"
            elif time_min is not None:
                transport = "пешком" if time_min <= 20 else "транспорт"
            else:
                transport = None
            return station, time_min, transport
        return None, None, None

    def extract_metro_dom(self, driver) -> Tuple[Optional[str], Optional[int], Optional[str]]:
        """DOM-фоллбэк для метро Авито."""
        station, time_min, transport_type = None, None, None
        try:
            metro_els = driver.find_elements(
                By.XPATH,
                "//span[contains(@class, 'style-item-address-georeferences-item')] | //div[contains(@data-marker, 'metro')]",
            )
            for el in metro_els:
                txt = self.clean_text(el.text)
                if not txt or txt.lower().startswith(("р-н ", "район ", "округ ", "г.о. ")):
                    continue
                parts = txt.split(",")
                cand_station = self.clean_text(parts[0].replace("м.", ""))
                if not cand_station:
                    continue
                station = cand_station
                if len(parts) > 1:
                    time_min = self._parse_metro_time(parts[1])
                    transport_type = "пешком" if "пеш" in parts[1].lower() else "транспорт"
                break
        except Exception:
            pass
        return station, time_min, transport_type

    @staticmethod
    def _normalize_seller_type(raw_label: str, is_company: Optional[bool] = None) -> Optional[str]:
        low = (raw_label or "").lower().strip()
        if "застройщик" in low:
            return "застройщик"
        if "агентств" in low or "компания" in low:
            return "агентство"
        if "риелтор" in low or "посредник" in low:
            return "частный риелтор"
        if "частн" in low or "собственник" in low:
            return "собственник"
        if is_company is True:
            return "агентство"
        if is_company is False and low:
            return low
        return low or None

    def extract(self, driver, url: str) -> Optional[RealEstateOffer]:
        """Главный метод извлечения данных карточки Авито."""
        oid_m = re.search(r"_(\d+)$", url) or re.search(r"/(\d+)(?:\?|$)", url)
        offer_id = oid_m.group(1) if oid_m else str(abs(hash(url)))

        self.wait_for_any_xpath(
            driver,
            ["//h1", "//div[contains(@data-marker, 'item-view/item-params')]"],
            timeout=8.0,
        )

        # Проверка на 404 / закрытое истекшее объявление без данных
        try:
            page_title = (driver.title or "").lower()
            h1_els = driver.find_elements(By.XPATH, "//h1")
            h1_low = (h1_els[0].text or "").lower() if h1_els else ""
            if is_avito_404_page(page_title, h1_low):
                logger.info(f"Закрытое/удаленное объявление Авито (404): {url}")
                return None
        except Exception:
            pass

        offer_dict: Dict[str, Any] = {
            "offer_id": offer_id,
            "url": url,
            "source": "avito",
            "city": self.city_slug,
            "title": "",
        }

        # 1. Базовый JSON-LD
        json_ld = self.extract_json_ld(driver)
        offer_dict.update(json_ld)

        # 2. Главный источник: window.__staticRouterHydrationData -> buyerItem
        buyer_item = self.extract_hydration_buyer_item(driver)
        raw_specs: Dict[str, str] = {}

        if buyer_item:
            item_obj = buyer_item.get("item") or {}

            if item_obj.get("title"):
                offer_dict["title"] = self.clean_text(item_obj["title"])
            if item_obj.get("price") is not None:
                p = self.parse_float(item_obj["price"])
                if p and p > 100_000:
                    offer_dict["price"] = p

            norm_price = (buyer_item.get("priceDataDTO") or {}).get("normalizedPrice")
            if norm_price:
                ppm2 = self.parse_float(norm_price)
                if ppm2 and 10_000 < ppm2 < 10_000_000:
                    offer_dict["price_per_m2"] = ppm2

            # Гео и адрес
            geo = item_obj.get("geo") or {}
            if geo.get("address"):
                offer_dict["address"] = self.clean_text(geo["address"])
            coords = geo.get("coords") or {}
            if coords.get("lat") and coords.get("lng"):
                offer_dict["latitude"] = self.parse_float(coords["lat"])
                offer_dict["longitude"] = self.parse_float(coords["lng"])

            # Метро из geo.references
            st, tm, tr = self.extract_metro_from_refs(geo.get("references") or [])
            if st:
                offer_dict["metro_station"] = st
                offer_dict["metro_time_min"] = tm
                offer_dict["metro_transport_type"] = tr

            # Полное описание (очищенное от HTML-тегов)
            raw_desc = item_obj.get("description") or item_obj.get("descriptionHtml")
            if raw_desc:
                cleaned_desc = self.clean_html_description(raw_desc)
                if cleaned_desc:
                    offer_dict["description"] = cleaned_desc

            # Продавец
            seller = buyer_item.get("seller") or {}
            if seller.get("name"):
                offer_dict["seller_name"] = self.clean_text(seller["name"])
            label_nom = (seller.get("labels") or {}).get("nominative", "")
            s_type = self._normalize_seller_type(label_nom, seller.get("isCompany"))
            if s_type:
                offer_dict["seller_type"] = s_type

            # Фото и планировка
            gallery = buyer_item.get("galleryInfo") or {}
            media = gallery.get("media") or []
            if media:
                offer_dict["photos_count"] = len(media)
            layout_urls = item_obj.get("realtyLayoutUrls") or []
            layout_idxs = gallery.get("realtyLayoutIndexes") or []
            offer_dict["has_floor_plan"] = bool(layout_urls or layout_idxs)

            # Дата публикации и просмотры
            if item_obj.get("sortFormatedDate"):
                offer_dict["publication_date"] = self.clean_text(item_obj["sortFormatedDate"])
            view_stat = buyer_item.get("viewStat") or {}
            if view_stat.get("totalViews") is not None:
                offer_dict["views_count"] = self.parse_int(view_stat["totalViews"])

            # Тип рынка из breadcrumbs и developmentInfo
            for bc in item_obj.get("breadcrumbs") or []:
                bc_name = (bc.get("name") or "").lower()
                if "новострой" in bc_name:
                    offer_dict["is_newbuilding"] = True
                elif "вторич" in bc_name and offer_dict.get("is_newbuilding") is None:
                    offer_dict["is_newbuilding"] = False

            dev_info = item_obj.get("developmentInfo")
            if isinstance(dev_info, dict):
                offer_dict["is_newbuilding"] = True
                if dev_info.get("name") or dev_info.get("developmentName"):
                    offer_dict["residential_complex"] = self.clean_text(
                        dev_info.get("name") or dev_info.get("developmentName")
                    )
                if dev_info.get("developerName"):
                    offer_dict["developer"] = self.clean_text(dev_info["developerName"])
                if dev_info.get("completionDate") or dev_info.get("deadline"):
                    offer_dict["completion_term"] = self.clean_text(
                        str(dev_info.get("completionDate") or dev_info.get("deadline"))
                    )

            # Сбор всех параметров из paramsBlock, advancedParamsBlock и houseParams
            blocks = [
                (buyer_item.get("paramsBlock") or {}).get("items") or [],
                (buyer_item.get("advancedParamsBlock") or {}).get("items") or [],
                ((item_obj.get("houseParams") or {}).get("data") or {}).get("items") or [],
            ]
            for block in blocks:
                if not isinstance(block, list):
                    continue
                for p in block:
                    if not isinstance(p, dict):
                        continue
                    # Пропускаем рекламные вставки (например, "Стоимость ремонта" от Авито с attributeId == 1)
                    if p.get("attributeId") == 1:
                        continue
                    n = self.clean_text(str(p.get("title") or p.get("name") or "")).lower()
                    v = self.clean_text(str(p.get("description") or p.get("value") or ""))
                    if n and v and n != "стоимость ремонта":
                        raw_specs[n] = v

        # 3. DOM-фоллбэки (если hydration неполный или для сверки)
        if not offer_dict.get("title"):
            try:
                title_el = driver.find_elements(By.XPATH, "//h1[contains(@data-marker, 'title')] | //h1")
                if title_el:
                    offer_dict["title"] = self.clean_text(title_el[0].text)
            except Exception:
                pass

        if not offer_dict.get("price"):
            try:
                meta_p = driver.find_elements(
                    By.XPATH, "//meta[@itemprop='price'] | //meta[@property='product:price:amount']"
                )
                if meta_p:
                    p = self.parse_float(meta_p[0].get_attribute("content"))
                    if p and p > 100_000:
                        offer_dict["price"] = p
            except Exception:
                pass

        if not offer_dict.get("price"):
            try:
                price_els = driver.find_elements(
                    By.XPATH,
                    "//span[contains(@data-marker, 'item-price')] | //span[contains(@itemprop, 'price')]",
                )
                for pe in price_els:
                    txt = self.clean_text(pe.text)
                    if txt and ("₽" in txt or "руб" in txt.lower()):
                        p = self.parse_float(txt)
                        if p and p > 100_000:
                            offer_dict["price"] = p
                            break
            except Exception:
                pass

        if not offer_dict.get("latitude") or not offer_dict.get("longitude"):
            try:
                meta_geo = driver.find_elements(
                    By.XPATH, "//meta[@name='geo.position'] | //meta[@property='ya:ovs:latitude']"
                )
                if meta_geo:
                    content = meta_geo[0].get_attribute("content")
                    if content and "," in content:
                        parts = content.split(",")
                        lat, lon = self.parse_float(parts[0]), self.parse_float(parts[1])
                        if lat and lon:
                            offer_dict["latitude"], offer_dict["longitude"] = lat, lon
            except Exception:
                pass

        if not offer_dict.get("address"):
            try:
                addr_el = driver.find_elements(
                    By.XPATH,
                    "//span[contains(@class, 'style-item-address__string')] | //div[contains(@itemprop, 'address')]",
                )
                if addr_el:
                    offer_dict["address"] = self.clean_text(addr_el[0].text)
            except Exception:
                pass

        if not offer_dict.get("metro_station"):
            st, tm, tr = self.extract_metro_dom(driver)
            if st:
                offer_dict["metro_station"] = st
                offer_dict["metro_time_min"] = tm
                offer_dict["metro_transport_type"] = tr

        if not offer_dict.get("description"):
            try:
                desc_el = driver.find_elements(
                    By.XPATH,
                    "//div[contains(@data-marker, 'item-view/item-description')] | //p[contains(@itemprop, 'description')]",
                )
                if desc_el:
                    offer_dict["description"] = self.clean_text(desc_el[0].text)
            except Exception:
                pass

        if not offer_dict.get("seller_name"):
            try:
                seller_el = driver.find_elements(
                    By.XPATH,
                    "//div[contains(@data-marker, 'seller-info/name')] | //a[contains(@data-marker, 'seller-link/link')]",
                )
                if seller_el:
                    offer_dict["seller_name"] = self.clean_text(seller_el[0].text)
                seller_badge = driver.find_elements(By.XPATH, "//div[contains(@data-marker, 'seller-info/label')]")
                if seller_badge and not offer_dict.get("seller_type"):
                    offer_dict["seller_type"] = self._normalize_seller_type(seller_badge[0].text)
            except Exception:
                pass

        if offer_dict.get("photos_count") is None:
            try:
                images = driver.find_elements(
                    By.XPATH,
                    "//li[contains(@data-marker, 'image-preview/item')] | //div[contains(@class, 'gallery-extended')]//img",
                )
                if images:
                    offer_dict["photos_count"] = len(images)
            except Exception:
                pass

        # Дополняем raw_specs из DOM, если какие-то параметры видны только в DOM
        dom_specs = self.extract_dom_params(driver)
        for k, v in dom_specs.items():
            if k not in raw_specs:
                raw_specs[k] = v

        # 4. Унифицированный маппинг всех параметров
        mapped_keys: Set[str] = set()
        for label, val in raw_specs.items():
            if self.map_spec_pair(offer_dict, label, val):
                mapped_keys.add(label)

        # Дополняем комнаты из заголовка, если не задано
        if offer_dict.get("rooms") is None and offer_dict.get("title"):
            r, is_st = self.parse_rooms_from_text(offer_dict["title"])
            if r is not None:
                offer_dict["rooms"] = r
            if is_st:
                offer_dict["is_studio"] = True

        return self.finalize_offer(offer_dict, raw_specs, mapped_keys)
