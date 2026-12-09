"""
Экстрактор детальных данных объявлений Яндекс.Недвижимости.
Интегрирует JSON-LD, актуальные цены (включая скидки), теги сделки/ЖК/класса жилья,
блоки параметров (OfferCardHighlight, OfferCardDetailsFeatures, OfferCardBuildingFeatures),
гео-координаты, точное метро (станция/время/способ), продавца vs застройщика,
автоматическое раскрытие аккордеонов ('ещё N характеристик', 'Подробнее') и полное описание.
"""

from __future__ import annotations

import json
import logging
import re
import time
from datetime import datetime
from typing import Any, Dict, List, Optional, Set, Tuple, Union

from selenium.webdriver.common.by import By

from parser.extractors.base import BaseExtractor
from parser.schema import (
    RealEstateOffer,
    compute_days_on_market,
    compute_price_change_pct,
    utc_now_iso,
)

logger = logging.getLogger("YandexExtractor")

YANDEX_CLOSED_MARKERS: Tuple[str, ...] = (
    "объявление снято",
    "снято с публикации",
    "объявление удалено",
    "объявление устарело",
    "устарело или снято",
    "объявление закрыто",
    "объявление больше не актуально",
    "объявление не найдено",
    "страница не найдена",
    "к сожалению, это объявление",
)


def is_yandex_closed_page(
    current_url: str = "",
    title: str = "",
    page_text: str = "",
) -> Tuple[bool, str]:
    """Определяет по URL/заголовку/тексту страницы Яндекса, что объявление снято, удалено или 404."""
    low_url = (current_url or "").lower()
    low_title = (title or "").lower()
    low_text = (page_text or "").lower()

    if low_url and "/offer/" not in low_url and "realty.yandex" in low_url:
        return True, "redirect_from_offer"

    if "404" in low_title or "страница не найдена" in low_title or "объявление не найдено" in low_title:
        return True, "not_found_404"

    for marker in YANDEX_CLOSED_MARKERS:
        if marker in low_title or marker in low_text:
            return True, f"marker:{marker}"

    stripped_title = low_title.strip()
    if stripped_title in ("снято", "устарело", "закрыто"):
        return True, f"title:{stripped_title}"

    return False, ""


def mark_offer_closed(
    existing_offer: Union[RealEstateOffer, Dict[str, Any]],
    checked_at: Optional[str] = None,
) -> RealEstateOffer:
    """
    Переводит существующее объявление в статус закрытого (is_closed=True)
    без удаления и без потери ранее собранных признаков и цены.
    """
    base = (
        existing_offer.model_dump()
        if isinstance(existing_offer, RealEstateOffer)
        else dict(existing_offer)
    )
    now_iso = checked_at or utc_now_iso()
    first_seen = base.get("first_seen_at") or base.get("parsed_at") or now_iso
    closed_at = base.get("closed_at") or now_iso
    base["first_seen_at"] = first_seen
    base["last_checked_at"] = now_iso
    base["closed_at"] = closed_at
    base["is_closed"] = True
    base["days_on_market"] = compute_days_on_market(
        first_seen_at=first_seen,
        last_checked_at=now_iso,
        closed_at=closed_at,
        is_closed=True,
    )
    if base.get("price") is not None and base.get("price_old") is not None and base.get("price_change_pct") is None:
        base["price_change_pct"] = compute_price_change_pct(base["price"], base["price_old"])
    return RealEstateOffer(**base)


class YandexExtractor(BaseExtractor):
    """Экстрактор для карточек Яндекс.Недвижимости (realty.yandex.ru)."""

    def expand_and_scroll(self, driver) -> None:
        """
        Прокручивает страницу для инициализации lazy-секций и раскрывает все аккордеоны
        ('ещё N характеристик', 'Подробнее', 'Все параметры', список метро) через быстрый JS.
        """
        try:
            click_js = """
                window.scrollTo(0, 1200);
                let clicked = 0;
                const els = document.querySelectorAll(
                    '[class*="ExpandableData__expandControl"], [class*="CardLocation__expandMetroListControl"], span, button, a'
                );
                for (const el of els) {
                    const cls = (el.className && typeof el.className === 'string') ? el.className : '';
                    const txt = (el.textContent || '').trim();
                    const isCtrl = cls.includes('ExpandableData__expandControl') || cls.includes('CardLocation__expandMetroListControl');
                    const isMore = (txt.length > 0 && txt.length < 45) && (
                        (txt.includes('ещё') && txt.includes('характеристик')) ||
                        txt.includes('Все параметры') || txt.includes('Показать все')
                    );
                    if ((isCtrl || isMore) && el.offsetParent !== null) {
                        try { el.click(); clicked++; } catch (e) {}
                    }
                }
                return clicked;
            """
            if driver.execute_script(click_js):
                time.sleep(0.12)
                driver.execute_script(click_js)
                time.sleep(0.08)
            driver.execute_script("window.scrollTo(0, 2200);")
        except Exception as e:
            logger.debug(f"Ошибка при скролле/раскрытии на странице Яндекса: {e}")

    def parse_json_ld(self, driver) -> Tuple[Dict[str, Any], Optional[str]]:
        """Извлекает структурированные данные Schema.org JSON-LD (плюс отдельно SEO-описание)."""
        data_out: Dict[str, Any] = {}
        seo_description: Optional[str] = None
        try:
            raw_scripts = driver.execute_script(
                "return Array.from(document.querySelectorAll(\"script[type='application/ld+json']\")).map(s => s.textContent || '');"
            ) or []
            for raw in raw_scripts:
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
                    node_type = node.get("@type")
                    if isinstance(node_type, list):
                        node_types = {str(t).lower() for t in node_type}
                    else:
                        node_types = {str(node_type or "").lower()}
                    if node_types & {"organization", "breadcrumblist", "website"}:
                        continue

                    if "name" in node and node["name"] and not data_out.get("title"):
                        data_out["title"] = self.clean_text(node["name"])

                    if "description" in node and node["description"] and not seo_description:
                        seo_description = self.clean_text(node["description"])

                    offer = node.get("offers") or node.get("offer")
                    if isinstance(offer, dict):
                        price = offer.get("price") or offer.get("priceSpecification", {}).get("price")
                        if price and not data_out.get("price"):
                            p = self.parse_float(price)
                            if p:
                                data_out["price"] = p
                    elif node.get("@type") == "Offer" and "price" in node and not data_out.get("price"):
                        p = self.parse_float(node.get("price"))
                        if p:
                            data_out["price"] = p

                    area = node.get("floorSize") or node.get("area")
                    if isinstance(area, dict):
                        val = area.get("value") or area.get("amount")
                        if val and not data_out.get("area_total"):
                            a = self.parse_float(val)
                            if a:
                                data_out["area_total"] = a
                    elif "floorSize" in node and not data_out.get("area_total"):
                        a = self.parse_float(node["floorSize"])
                        if a:
                            data_out["area_total"] = a

                    rooms = node.get("numberOfRooms")
                    if rooms is not None and data_out.get("rooms") is None:
                        r = self.parse_int(rooms)
                        if r is not None:
                            data_out["rooms"] = r

                    for f_key in ("floorNumber", "floorLevel"):
                        if f_key in node and data_out.get("floor") is None:
                            fl = self.parse_int(node[f_key])
                            if fl is not None:
                                data_out["floor"] = fl

                    floors = node.get("numberOfFloors") or node.get("floorCount")
                    if floors and data_out.get("floors_total") is None:
                        fl_tot = self.parse_int(floors)
                        if fl_tot is not None:
                            data_out["floors_total"] = fl_tot

                    geo = node.get("geo")
                    if isinstance(geo, dict) and not data_out.get("latitude"):
                        lat = self.parse_float(geo.get("latitude"))
                        lon = self.parse_float(geo.get("longitude"))
                        if lat and lon:
                            data_out["latitude"] = lat
                            data_out["longitude"] = lon

                    address = node.get("address")
                    if isinstance(address, dict) and not data_out.get("address"):
                        street = address.get("streetAddress", "")
                        locality = address.get("addressLocality", "")
                        addr_str = f"{locality}, {street}".strip(", ")
                        if addr_str and "садовническая ул., 82" not in addr_str.lower():
                            data_out["address"] = self.clean_text(addr_str)

                    if "image" in node:
                        imgs = node["image"]
                        cnt = len(imgs) if isinstance(imgs, list) else 1
                        if cnt > (data_out.get("photos_count") or 0):
                            data_out["photos_count"] = cnt
        except Exception as e:
            logger.debug(f"Ошибка парсинга JSON-LD Яндекс: {e}")
        return data_out, seo_description

    def parse_map_coordinates(self, driver) -> Optional[Tuple[float, float]]:
        """Ищет координаты в мета-тегах или скриптах карты через быстрый JS."""
        try:
            coords = driver.execute_script("""
                const m = document.querySelector("meta[property='ya:ovs:latitude'], meta[name='geo.position']");
                if (m && m.content && m.content.includes(',')) {
                    const p = m.content.split(',');
                    const la = parseFloat(p[0]), lo = parseFloat(p[1]);
                    if (la > 40 && la < 70 && lo > 20 && lo < 60) return [la, lo];
                }
                for (const s of document.querySelectorAll('script')) {
                    const t = s.textContent || '';
                    if (t.includes('latitude') && t.includes('longitude')) {
                        const m1 = t.match(/["']latitude["']\\s*:\\s*([0-9.]+)/);
                        const m2 = t.match(/["']longitude["']\\s*:\\s*([0-9.]+)/);
                        if (m1 && m2) {
                            const la = parseFloat(m1[1]), lo = parseFloat(m2[1]);
                            if (la > 40 && la < 70 && lo > 20 && lo < 60) return [la, lo];
                        }
                    }
                }
                return null;
            """)
            if coords and len(coords) == 2:
                return float(coords[0]), float(coords[1])
        except Exception:
            pass
        return None

    def extract_dom_snapshot(self, driver) -> Dict[str, Any]:
        """
        Собирает через один быстрый JS-вызов все ключевые зоны карточки Яндекс.Недвижимости
        (заголовок, актуальная и старая цена, дата/просмотры, фото/планировка, продавец,
        описание, метро, теги сделки, ЖК, класс жилья, характеристики и особенности дома).
        """
        return driver.execute_script("""
            const clean = (s) => (s || '').replace(/\\u00a0/g, ' ').replace(/\\s+/g, ' ').trim();
            const qAll = (sel, root = document) => Array.from(root.querySelectorAll(sel));
            const qFirst = (sel, root = document) => root.querySelector(sel);

            const out = {};

            // 1. Заголовок и адрес
            const h1 = qFirst('h1[class*="OfferCardSummaryInfo__description"], h1[class*="OfferCardHeader__title"], h1');
            out.title = h1 ? clean(h1.innerText) : '';

            const addrEl = qFirst('[class*="CardLocation__addressWrapper"] [class*="CardLocation__addressItem"]:not([class*="MetroWithTime"])');
            out.address = addrEl ? clean(addrEl.innerText) : '';

            // 2. Цены (текущая со скидкой, старая до скидки, за м2)
            const summaryInfo = qFirst('[class*="OfferCardSummaryInfo__root"], [class*="OfferCardSummary__description"]');
            if (summaryInfo) {
                const pEl = qFirst('[class*="OfferCardSummaryInfo__price--"], [class*="OfferCardSummaryInfo__price "]', summaryInfo);
                out.price_text = pEl ? clean(pEl.innerText) : '';
                const oldEl = qFirst('[class*="OfferCardSummaryInfo__oldPrice--"]', summaryInfo);
                out.old_price_text = oldEl ? clean(oldEl.innerText) : '';
                const ppm2El = qFirst('[class*="OfferCardSummaryInfo__pricePerMeterExtra"]', summaryInfo);
                out.ppm2_text = ppm2El ? clean(ppm2El.innerText) : '';
            }

            // 3. Шапка публикации и просмотры
            const hdrEl = qFirst('[class*="OfferCardSummaryHeader__text"]');
            out.header_text = hdrEl ? clean(hdrEl.innerText) : '';

            // 4. Галерея (точное кол-во фото, планировка)
            const galleryBadges = qAll('[class*="GalleryV2__badge"], [class*="GalleryV2Badge__badge"]').map(e => clean(e.innerText)).filter(Boolean);
            out.gallery_badges = galleryBadges;

            // 5. Теги у цены и превью ЖК
            out.summary_tags = qAll('[class*="OfferCardSummaryTags__badge"]').map(e => clean(e.innerText)).filter(Boolean);
            const sitePreviewTitle = qFirst('[class*="OfferCardSitePreview__title"]');
            out.site_title = sitePreviewTitle ? clean(sitePreviewTitle.innerText) : '';
            out.site_tags = qAll('[class*="OfferCardSitePreview__tag--"]').map(e => clean(e.innerText)).filter(Boolean);
            out.breadcrumbs = qAll('[class*="OfferCard__breadcrumbs"] a, [class*="BreadcrumbsNew__container"] a').map(e => clean(e.innerText)).filter(Boolean);

            // 6. Продавец (исключая рекламные баннеры SellerPromoBanner)
            const sellerInfo = {};
            const summaryAuth = qFirst('[class*="OfferCardSummary__author"]');
            const authorInfoRoot = qFirst('[class*="OfferCard__authorInfo"], [class*="OfferCardAuthorInfo__author"]');
            const authScopes = [summaryAuth, authorInfoRoot].filter(Boolean);
            for (const sc of authScopes) {
                if (!sellerInfo.name) {
                    const devName = qFirst('[class*="OfferCardDevBadge__name"], [class*="OfferCardAuthorStats__authorLink"]', sc);
                    const authName = qFirst('[class*="AuthorName__name"]', sc);
                    const agencyRoot = sc.className && sc.className.includes('Agency') ? sc : qFirst('[class*="OfferCardAgencyAuthorBadge"]', sc);
                    if (devName) {
                        sellerInfo.name = clean(devName.innerText);
                        sellerInfo.type = 'застройщик';
                    } else if (authName) {
                        sellerInfo.name = clean(authName.innerText);
                        const catEl = qFirst('[class*="AuthorCategory__category"]', sc);
                        sellerInfo.type = catEl ? clean(catEl.innerText) : '';
                    } else if (agencyRoot && clean(agencyRoot.innerText)) {
                        sellerInfo.raw_agency = clean(agencyRoot.innerText);
                        sellerInfo.type = 'агентство';
                    }
                }
            }
            if (authorInfoRoot && !sellerInfo.name) {
                sellerInfo.author_lines = (authorInfoRoot.innerText || '').split('\\n').map(clean).filter(Boolean);
            }
            // Дополнительный поиск агентства в тексте OfferCardSummary__bottomInfo
            const bottomInfo = qFirst('[class*="OfferCardSummary__bottomInfo"]');
            if (bottomInfo && !sellerInfo.name) {
                sellerInfo.bottom_lines = (bottomInfo.innerText || '').split('\\n').map(clean).filter(Boolean);
            }
            out.seller = sellerInfo;

            // 7. Полное описание (СТРОГО OfferCardTextDescription__text, без рекламного баннера в шапке!)
            const descEl = qFirst('[class*="OfferCardTextDescription__text"]');
            out.description = descEl ? (descEl.textContent || '').replace(/\\u00a0/g, ' ').trim() : '';

            // 8. Метро (только из основной карточки, не из похожих ЖК!)
            const locRoot = qFirst('[class*="OfferCardSummary__location"], [class*="OfferCardExtendedLocationInfo"]');
            const metroList = [];
            if (locRoot) {
                for (const mEl of qAll('[class*="MetroWithTime"]', locRoot)) {
                    if (mEl.closest('[class*="SiteSnippet"]') || mEl.closest('[class*="NearbySites"]')) continue;
                    const nameEl = qFirst('[class*="MetroWithTime__metro"], [class*="MetroStation__title"], [class*="MetroWithTime__title"]', mEl);
                    const timeEl = qFirst('[class*="MetroWithTime__time"], [class*="MetroWithTime__distance"]', mEl);
                    const name = nameEl ? clean(nameEl.innerText) : '';
                    const timeStr = timeEl ? clean(timeEl.innerText) : '';
                    if (name) metroList.push({name, timeStr, html: mEl.outerHTML.slice(0, 500)});
                }
            }
            out.metros = metroList;

            // Блок иконок расположения (там явно написано "пешком" / "на транспорте")
            out.loc_icons = qAll('[class*="CardLocationIcons__item"]').map(e => clean(e.innerText)).filter(Boolean);

            // 9. Основные характеристики (Highlights, DetailsFeatures, BuildingFeatures, SummaryInfoItem)
            out.highlights = qAll('[class*="OfferCardHighlight__container"]').map(node => ({
                val: clean((qFirst('[class*="value"]', node) || {}).innerText),
                lbl: clean((qFirst('[class*="label"]', node) || {}).innerText),
            })).filter(x => x.val && x.lbl);

            out.details_features = qAll('[class*="OfferCardDetailsFeatures"] [class*="OfferCardFeature__text"]').map(e => clean(e.innerText)).filter(Boolean);
            out.building_features = qAll('[class*="OfferCardBuildingFeatures"] [class*="OfferCardFeature__text"]').map(e => clean(e.innerText)).filter(Boolean);

            out.summary_info_items = qAll('[class*="OfferCardSummaryInfoItem"]').map(it => {
                const parts = qAll('div, span', it).map(p => clean(p.innerText)).filter(Boolean);
                return parts.length >= 2 ? {val: parts[0], lbl: parts[parts.length - 1]} : null;
            }).filter(Boolean);

            return out;
        """) or {}

    @staticmethod
    def _parse_pub_and_views(header_text: str) -> Tuple[Optional[str], Optional[int]]:
        if not header_text:
            return None, None
        pub = header_text
        views = None
        m_views = re.search(r"(\d+)\s*просмотр", header_text, re.IGNORECASE)
        if m_views:
            views = int(m_views.group(1))
        if "," in header_text:
            pub = header_text.split(",", 1)[0].strip()
        return pub or None, views

    @staticmethod
    def _parse_seller(seller_info: Dict[str, Any]) -> Tuple[Optional[str], Optional[str]]:
        if not seller_info:
            return None, None
        raw_type = (seller_info.get("type") or "").lower()
        name = seller_info.get("name")

        if not name and seller_info.get("author_lines"):
            lines = seller_info["author_lines"]
            if lines:
                cand_name = lines[0]
                if not any(m in cand_name.lower() for m in ("посмотреть", "телефон", "заметк", "год основания")):
                    name = cand_name
            for ln in lines[1:4]:
                low_ln = ln.lower()
                if any(t in low_ln for t in ("агентств", "собственник", "частный", "риелтор", "застройщик")):
                    raw_type = low_ln
                    break

        if not name and seller_info.get("raw_agency"):
            lines = [ln.strip() for ln in seller_info["raw_agency"].splitlines() if ln.strip()]
            if lines:
                name = lines[-1] if len(lines) > 1 else lines[0].split("•")[0].strip()

        if not name and seller_info.get("bottom_lines"):
            for ln in seller_info["bottom_lines"]:
                if "•" in ln and ("агент" in ln.lower() or "риелтор" in ln.lower()):
                    raw_type = "агентство"
                    idx = seller_info["bottom_lines"].index(ln)
                    if idx + 1 < len(seller_info["bottom_lines"]):
                        cand = seller_info["bottom_lines"][idx + 1]
                        if "добавить заметку" not in cand.lower():
                            name = cand
                    if not name:
                        name = ln.split("•")[0].strip()
                    break

        if name:
            name = re.sub(r"^застройщик(?:и)?[:\s]+", "", name, flags=re.IGNORECASE).strip()

        seller_type = None
        if "застройщик" in raw_type:
            seller_type = "застройщик"
        elif "частный агент" in raw_type or "риелтор" in raw_type:
            seller_type = "частный риелтор"
        elif "агент" in raw_type:
            seller_type = "агентство"
        elif "собственник" in raw_type:
            seller_type = "собственник"
        elif raw_type:
            seller_type = raw_type

        return name or None, seller_type

    def _resolve_metro(
        self,
        metros: List[Dict[str, str]],
        loc_icons: List[str],
    ) -> Tuple[Optional[str], Optional[int], Optional[str]]:
        if not metros:
            return None, None, None

        first = metros[0]
        station = self.clean_text(first.get("name", ""))
        time_min = self.parse_int(first.get("timeStr", ""))
        transport_type: Optional[str] = None

        # 1. Ищем точный способ передвижения в CardLocationIcons ("Станция Раменки 10 мин. пешком")
        st_low = station.lower()
        for icon_txt in loc_icons:
            low = icon_txt.lower()
            if st_low and st_low in low:
                if "пешком" in low:
                    transport_type = "пешком"
                    break
                if "транспорт" in low or "авто" in low:
                    transport_type = "транспорт"
                    break

        # 2. Проверка по SVG / классам MetroWithTime
        if not transport_type:
            html_raw = (first.get("html") or "").lower()
            if "pedestrian" in html_raw or "walk" in html_raw:
                transport_type = "пешком"
            elif "transport" in html_raw or "bus" in html_raw or "car" in html_raw:
                transport_type = "транспорт"

        if not transport_type and time_min is not None:
            transport_type = "пешком" if time_min <= 20 else "транспорт"

        return station or None, time_min, transport_type

    def extract(
        self,
        driver,
        url: str,
        existing_offer: Optional[Union[RealEstateOffer, Dict[str, Any]]] = None,
    ) -> Optional[RealEstateOffer]:
        """Главный метод извлечения полной информации об объявлении Яндекс.Недвижимости."""
        oid_m = re.search(r"/offer/(\d+)", url)
        offer_id = oid_m.group(1) if oid_m else str(abs(hash(url)))

        # Ждем отрисовки карточки при eager-стратегии
        self.wait_for_any_xpath(
            driver,
            ["//h1", "//div[contains(@class, 'OfferCardSummary')]"],
            timeout=8.0,
        )

        # Проверка редиректа удаленного объявления на страницу поиска категории Яндекса или 404
        curr_url = getattr(driver, "current_url", "") or ""
        page_title = getattr(driver, "title", "") or ""
        page_source = getattr(driver, "page_source", "") or ""
        is_closed_early, closed_reason = is_yandex_closed_page(curr_url, page_title, page_source)
        if closed_reason in ("redirect_from_offer", "not_found_404"):
            logger.info(
                "Удаленное/перенаправленное объявление Яндекс (%s, url=%s -> %s)",
                closed_reason,
                url,
                curr_url,
            )
            if existing_offer is not None:
                return mark_offer_closed(existing_offer)
            return None

        # Раскрываем скрытые характеристики и описание
        self.expand_and_scroll(driver)

        offer_dict: Dict[str, Any] = {
            "offer_id": offer_id,
            "url": url,
            "source": "yandex",
            "city": self.city_slug,
            "title": "",
        }
        now_iso = utc_now_iso()
        offer_dict["last_checked_at"] = now_iso

        # 1. Базовый JSON-LD
        json_ld, seo_desc = self.parse_json_ld(driver)
        offer_dict.update(json_ld)

        # 2. Единый снимок DOM карточки
        snap = self.extract_dom_snapshot(driver)

        if snap.get("title"):
            offer_dict["title"] = snap["title"]
        if snap.get("address"):
            offer_dict["address"] = snap["address"]

        # Проверка маркеров снятия/удаления в заголовке, бейджах или тексте страницы
        title_for_check = " ".join(filter(None, [page_title, snap.get("title", ""), snap.get("header_text", "")]))
        is_closed_dom, dom_reason = is_yandex_closed_page(curr_url, title_for_check, page_source)
        if is_closed_early or is_closed_dom:
            offer_dict["is_closed"] = True
            offer_dict["closed_at"] = now_iso
            logger.info("Обнаружен маркер закрытого объявления Яндекс (%s): %s", dom_reason or closed_reason, url)

        # 3. Цены (актуальная после скидки + старая цена)
        if snap.get("price_text"):
            p = self.parse_float(snap["price_text"])
            if p and p > 100_000:
                if snap.get("old_price_text"):
                    old_p = self.parse_float(snap["old_price_text"])
                    if old_p and old_p > p:
                        offer_dict["price_old"] = old_p
                offer_dict["price"] = p

        if snap.get("ppm2_text"):
            ppm2 = self.parse_float(snap["ppm2_text"])
            if ppm2 and 10_000 < ppm2 < 10_000_000:
                offer_dict["price_per_m2"] = ppm2

        if not offer_dict.get("price"):
            try:
                meta_prices = driver.find_elements(
                    By.XPATH, "//meta[@itemprop='price'] | //meta[@property='product:price:amount']"
                )
                if meta_prices:
                    p = self.parse_float(meta_prices[0].get_attribute("content"))
                    if p and p > 100_000:
                        offer_dict["price"] = p
            except Exception:
                pass

        # 4. Координаты
        if not offer_dict.get("latitude") or not offer_dict.get("longitude"):
            coords = self.parse_map_coordinates(driver)
            if coords:
                offer_dict["latitude"], offer_dict["longitude"] = coords

        # 5. Метро
        m_st, m_tm, m_tr = self._resolve_metro(snap.get("metros", []), snap.get("loc_icons", []))
        if m_st:
            offer_dict["metro_station"] = m_st
        if m_tm is not None:
            offer_dict["metro_time_min"] = m_tm
        if m_tr:
            offer_dict["metro_transport_type"] = m_tr

        # 6. Публикация, просмотры, фото, планировка
        pub_date, views = self._parse_pub_and_views(snap.get("header_text", ""))
        if pub_date:
            offer_dict["publication_date"] = pub_date
        if views is not None:
            offer_dict["views_count"] = views

        for badge in snap.get("gallery_badges", []):
            low = badge.lower()
            m_ph = re.search(r"(\d+)\s*фото", low)
            if m_ph:
                offer_dict["photos_count"] = int(m_ph.group(1))
            if "планировк" in low or "план этажа" in low:
                offer_dict["has_floor_plan"] = True

        # 7. Продавец
        s_name, s_type = self._parse_seller(snap.get("seller", {}))
        if s_name:
            offer_dict["seller_name"] = s_name
        if s_type:
            offer_dict["seller_type"] = s_type

        # 8. Полное описание (приоритет DOM-описанию, SEO-мета только если не автозаглушка Яндекса)
        dom_desc = self.clean_text(snap.get("description"))
        if dom_desc and len(dom_desc) > 15:
            offer_dict["description"] = dom_desc
        elif seo_desc:
            seo_low = seo_desc.lower()
            if "характеристики, описание и фото" not in seo_low and "свежих объявлений" not in seo_low:
                offer_dict["description"] = seo_desc

        # 9. ЖК из OfferCardSitePreview или Breadcrumbs
        site_title = snap.get("site_title", "")
        breadcrumbs = snap.get("breadcrumbs", [])
        m_jk = re.search(r"((?:ЖК|МФК)\s*«[^»]+»)", site_title)
        if m_jk:
            offer_dict["residential_complex"] = m_jk.group(1)
        else:
            for bc in breadcrumbs:
                if re.search(r"(?:ЖК|МФК)\s*«[^»]+»", bc):
                    offer_dict["residential_complex"] = bc
                    break
            if not offer_dict.get("residential_complex") and site_title and breadcrumbs:
                last_bc = breadcrumbs[-1]
                if not re.search(r"(?:студи|комнатн|квартир|купить|недвижимость)", last_bc, re.IGNORECASE):
                    offer_dict["residential_complex"] = last_bc

        # 10. Сбор ВСЕХ чистых спецификаций в raw_parameters (без мусора футера и дублей)
        raw_specs: Dict[str, str] = {}

        def _add_spec(lbl: str, val: str) -> None:
            k = self.clean_text(lbl).lower()
            v = self.clean_text(val)
            if k and v and k not in raw_specs:
                raw_specs[k] = v

        # 10.1 Highlights (верхние плитки характеристик)
        for hl in snap.get("highlights", []):
            lbl = hl["lbl"].lower()
            val = hl["val"]
            if re.fullmatch(r"из\s*\d+", lbl):
                fl_m = re.search(r"\d+", val)
                tot_m = re.search(r"из\s*(\d+)", lbl)
                if fl_m and tot_m:
                    _add_spec("этаж/этажей", f"{fl_m.group(0)} из {tot_m.group(1)}")
                    continue
            # Если в highlight написано "срок сдачи: 2027 год", не мешаем с годом постройки
            _add_spec(lbl, val)

        # 10.2 SummaryInfoItem (альтернативный шаблон карточки)
        for si in snap.get("summary_info_items", []):
            _add_spec(si["lbl"], si["val"])

        # 10.3 Чипы особенностей квартиры (DetailsFeatures) и дома (BuildingFeatures)
        for chip in snap.get("details_features", []) + snap.get("building_features", []):
            if len(chip) > 150:
                continue
            if " — " in chip:
                k, v = chip.split(" — ", 1)
                _add_spec(k, v)
            elif ":" in chip:
                k, v = chip.split(":", 1)
                _add_spec(k, v)
            elif chip.lower().startswith(("застройщик ", "застройщики ")):
                _add_spec("застройщик", chip)
            else:
                _add_spec(chip, chip)

        # 10.4 Теги сделки и превью ЖК
        for tag in snap.get("summary_tags", []) + snap.get("site_tags", []):
            low = tag.lower()
            if "\n" in tag or len(tag) > 80:
                continue
            if low.startswith("срок сдачи"):
                if "кв." in low and "кв." not in (raw_specs.get("срок сдачи", "") or "").lower():
                    raw_specs["срок сдачи"] = tag
                else:
                    _add_spec("срок сдачи", tag)
            elif re.match(r"^сдан в\s+\d{4}", low):
                _add_spec("год постройки", tag)
            else:
                _add_spec(tag, tag)

        # 11. Унифицированный маппинг всех собранных параметров
        mapped_keys: Set[str] = set()
        for label, val in raw_specs.items():
            if self.map_spec_pair(offer_dict, label, val):
                mapped_keys.add(label)

        # 12. Точное разделение новостройки и вторички
        if offer_dict.get("is_newbuilding") is None:
            curr_yr = datetime.now().year
            by = offer_dict.get("building_year")
            deal_low = (offer_dict.get("deal_type") or "").lower()
            if "первичн" in deal_low or (by and by > curr_yr):
                offer_dict["is_newbuilding"] = True
            elif "вторич" in deal_low or (by and by <= curr_yr - 2):
                offer_dict["is_newbuilding"] = False

        # Если продавец — застройщик и developer еще пуст, дублируем
        if offer_dict.get("seller_type") == "застройщик" and offer_dict.get("seller_name") and not offer_dict.get("developer"):
            offer_dict["developer"] = offer_dict["seller_name"]

        # Комнаты из заголовка (если JSON-LD не дал)
        if offer_dict.get("rooms") is None and offer_dict.get("title"):
            r, is_st = self.parse_rooms_from_text(offer_dict["title"])
            if r is not None:
                offer_dict["rooms"] = r
            if is_st:
                offer_dict["is_studio"] = True

        # Площадь из заголовка (резерв)
        if offer_dict.get("area_total") is None and offer_dict.get("title"):
            m_area = re.search(r"(\d+(?:[.,]\d+)?)\s*м²", offer_dict["title"])
            if m_area:
                offer_dict["area_total"] = self.parse_float(m_area.group(1))

        # Если страница была снята и не содержит новых данных, но передан existing_offer — сохраняем все старые признаки
        if existing_offer is not None:
            prev = (
                existing_offer.model_dump()
                if isinstance(existing_offer, RealEstateOffer)
                else dict(existing_offer)
            )
            if offer_dict.get("is_closed"):
                return mark_offer_closed(prev, checked_at=now_iso)
            # При активной перепроверке сохраняем first_seen_at и не теряем ранее известные признаки
            offer_dict.setdefault("first_seen_at", prev.get("first_seen_at") or prev.get("parsed_at") or now_iso)
            for k, v in prev.items():
                if k in ("last_checked_at", "closed_at", "days_on_market", "price_change_pct"):
                    continue
                if offer_dict.get(k) in (None, "", {}) and v not in (None, "", {}):
                    offer_dict[k] = v

        if offer_dict.get("is_closed") and offer_dict.get("area_total") is None and not raw_specs:
            if existing_offer is not None:
                return mark_offer_closed(existing_offer, checked_at=now_iso)
            return None

        return self.finalize_offer(offer_dict, raw_specs, mapped_keys)
