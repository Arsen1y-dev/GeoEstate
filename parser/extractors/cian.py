"""
Экстрактор детальных данных объявлений Циан (cian.ru).
Интегрирует встроенное состояние window._cianConfig['frontend-offer-card'] (defaultState.offerData),
данные БТИ (bti.houseData), Schema.org JSON-LD и DOM-блоки характеристик.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Set

from selenium.webdriver.common.by import By

from parser.extractors.base import BaseExtractor
from parser.schema import RealEstateOffer

logger = logging.getLogger("CianExtractor")

_CIAN_MATERIAL_MAP = {
    "brick": "кирпичный",
    "monolith": "монолитный",
    "monolithBrick": "кирпично-монолитный",
    "panel": "панельный",
    "block": "блочный",
    "wood": "деревянный",
    "stalin": "сталинский",
}

_CIAN_REPAIR_MAP = {
    "design": "дизайнерский",
    "euro": "евроремонт",
    "cosmetic": "косметический",
    "no": "без ремонта",
}

_CIAN_WINDOWS_MAP = {
    "yard": "во двор",
    "street": "на улицу",
    "yardAndStreet": "во двор и на улицу",
}


class CianExtractor(BaseExtractor):
    """Экстрактор для карточек объявлений Циан."""

    def extract_offer_data(self, driver) -> Dict[str, Any]:
        """Читает defaultState.offerData из window._cianConfig['frontend-offer-card']."""
        try:
            res = driver.execute_script("""
                const cfg = window._cianConfig && window._cianConfig['frontend-offer-card'];
                if (!Array.isArray(cfg)) return null;
                const ds = cfg.find(x => x && x.key === 'defaultState');
                if (ds && ds.value && ds.value.offerData) return ds.value.offerData;
                return null;
            """)
            if isinstance(res, dict):
                return res
        except Exception as e:
            logger.debug(f"Ошибка чтения _cianConfig на Циан: {e}")
        return {}

    def extract_dom_params(self, driver) -> Dict[str, str]:
        """DOM-резерв для характеристик, фактоидов и условий сделки на Циан."""
        raw_specs: Dict[str, str] = {}
        try:
            items = driver.find_elements(
                By.XPATH,
                "//div[@data-name='OfferSummaryInfoItem'] | "
                "//div[@data-name='ObjectFactoidsItem'] | "
                "//div[@data-name='OfferFactItem']",
            )
            for it in items:
                lines = [self.clean_text(ln) for ln in (it.text or "").splitlines() if self.clean_text(ln)]
                if len(lines) >= 2:
                    lbl = lines[0].lower()
                    val = lines[1]
                    if lbl and val and "цена за метр" not in lbl:
                        raw_specs[lbl] = val
        except Exception:
            pass
        return raw_specs

    def extract(self, driver, url: str) -> Optional[RealEstateOffer]:
        """Главный метод извлечения полной информации об объявлении Циан."""
        oid_m = re.search(r"/flat/(\d+)", url) or re.search(r"/(\d+)/?(?:\?|$)", url)
        offer_id = oid_m.group(1) if oid_m else str(abs(hash(url)))

        self.wait_for_any_xpath(
            driver,
            ["//div[@data-name='OfferTitleNew']", "//div[@data-name='OfferSummaryInfoLayout']", "//h1"],
            timeout=8.0,
        )

        offer_dict: Dict[str, Any] = {
            "offer_id": offer_id,
            "url": url,
            "source": "cian",
            "city": self.city_slug,
            "title": "",
        }
        raw_specs: Dict[str, str] = {}

        offer_data = self.extract_offer_data(driver)
        if offer_data:
            o = offer_data.get("offer") or {}
            bti = (offer_data.get("bti") or {}).get("houseData") or {}
            price_info = offer_data.get("priceInfo") or {}
            agent = offer_data.get("agent") or {}
            stats = offer_data.get("stats") or {}

            # 1. Заголовок и категория
            helmet_title = (offer_data.get("pageHelmetData") or {}).get("title") or ""
            if helmet_title:
                offer_dict["title"] = self.clean_text(helmet_title)

            if o.get("category") == "flatShareSale":
                offer_dict["is_share"] = True
            if o.get("flatType") == "studio":
                offer_dict["is_studio"] = True
                offer_dict["rooms"] = 0
            if o.get("isApartments"):
                offer_dict["is_apartments"] = True
            if o.get("roomsCount") is not None and offer_dict.get("rooms") is None:
                offer_dict["rooms"] = self.parse_int(o["roomsCount"])

            # 2. Цена
            price_val = o.get("priceTotalRur") or o.get("priceTotal") or (o.get("bargainTerms") or {}).get("price")
            if price_val is not None:
                p = self.parse_float(price_val)
                if p and p > 100_000:
                    offer_dict["price"] = p

            if price_info.get("pricePerSquareValue") is not None:
                ppm2 = self.parse_float(price_info["pricePerSquareValue"])
                if ppm2 and 10_000 < ppm2 < 10_000_000:
                    offer_dict["price_per_m2"] = ppm2

            # 3. Площади и этаж
            if o.get("totalArea") is not None:
                offer_dict["area_total"] = self.parse_float(o["totalArea"])
            area_parts = o.get("areaParts")
            if isinstance(area_parts, dict):
                if area_parts.get("livingArea"):
                    offer_dict["area_living"] = self.parse_float(area_parts["livingArea"])
                if area_parts.get("kitchenArea"):
                    offer_dict["area_kitchen"] = self.parse_float(area_parts["kitchenArea"])
            if o.get("floorNumber") is not None:
                offer_dict["floor"] = self.parse_int(o["floorNumber"])

            # 4. Параметры здания и БТИ
            bld = o.get("building") or {}
            if bld.get("floorsCount") or bti.get("floorMax"):
                offer_dict["floors_total"] = self.parse_int(bld.get("floorsCount") or bti.get("floorMax"))
            if bld.get("buildYear") or bti.get("yearRelease"):
                yr = self.parse_int(bld.get("buildYear") or bti.get("yearRelease"))
                if yr and 1700 <= yr <= 2035:
                    offer_dict["building_year"] = yr
            if bld.get("ceilingHeight"):
                ch = self.parse_float(bld["ceilingHeight"])
                if ch and 1.8 <= ch <= 8.0:
                    offer_dict["ceiling_height"] = ch
            mat = bld.get("materialType") or bld.get("houseMaterialType") or bti.get("houseMaterialType")
            if mat and mat in _CIAN_MATERIAL_MAP:
                offer_dict["building_type"] = _CIAN_MATERIAL_MAP[mat]
            if bti.get("seriesName"):
                offer_dict["building_series"] = self.clean_text(bti["seriesName"])
            if bti.get("entrances") is not None:
                offer_dict["entrances_count"] = self.parse_int(bti["entrances"])
            if bti.get("flatCount") is not None:
                offer_dict["flats_in_building"] = self.parse_int(bti["flatCount"])
            if bti.get("isEmergency") is not None:
                offer_dict["house_emergency"] = bool(bti["isEmergency"])
            if bld.get("hasGarbageChute") is not None:
                offer_dict["has_garbage_chute"] = bool(bld["hasGarbageChute"])

            p_lifts = o.get("passengerLiftsCount") if o.get("passengerLiftsCount") is not None else bld.get("passengerLiftsCount")
            c_lifts = o.get("cargoLiftsCount") if o.get("cargoLiftsCount") is not None else bld.get("cargoLiftsCount")
            if p_lifts is not None:
                offer_dict["elevator_passenger_count"] = self.parse_int(p_lifts)
            if c_lifts is not None:
                offer_dict["elevator_cargo_count"] = self.parse_int(c_lifts)
            if o.get("hasLift") is not None:
                offer_dict["has_elevator"] = bool(o["hasLift"])
            elif (offer_dict.get("elevator_passenger_count") or 0) > 0 or (offer_dict.get("elevator_cargo_count") or 0) > 0:
                offer_dict["has_elevator"] = True

            # 5. Ремонт, окна, балконы, санузел, сделка
            rep = o.get("repairType")
            if rep and rep in _CIAN_REPAIR_MAP:
                offer_dict["renovation"] = self.normalize_renovation(_CIAN_REPAIR_MAP[rep])
            win = o.get("windowsViewType")
            if win and win in _CIAN_WINDOWS_MAP:
                offer_dict["windows_view"] = _CIAN_WINDOWS_MAP[win]

            balc = self.parse_int(o.get("balconiesCount")) or 0
            logg = self.parse_int(o.get("loggiasCount")) or 0
            if balc and logg:
                offer_dict["balcony_type"] = self.normalize_balcony(f"{balc} балкон, {logg} лоджия")
            elif balc:
                offer_dict["balcony_type"] = self.normalize_balcony("балкон" if balc == 1 else f"{balc} балкона")
            elif logg:
                offer_dict["balcony_type"] = self.normalize_balcony("лоджия" if logg == 1 else f"{logg} лоджии")

            sep_wc = self.parse_int(o.get("separateWcsCount")) or 0
            comb_wc = self.parse_int(o.get("combinedWcsCount")) or 0
            if sep_wc and comb_wc:
                offer_dict["bathroom_type"] = "несколько (совмещенный и раздельный)"
            elif sep_wc + comb_wc > 1:
                offer_dict["bathroom_type"] = "несколько"
            elif sep_wc == 1:
                offer_dict["bathroom_type"] = "раздельный"
            elif comb_wc == 1:
                offer_dict["bathroom_type"] = "совмещенный"

            bt = o.get("bargainTerms") or {}
            if bt.get("mortgageAllowed") is not None:
                offer_dict["has_mortgage"] = bool(bt["mortgageAllowed"])
            if bt.get("saleType") == "free":
                offer_dict["sale_method"] = "свободная продажа"
            elif bt.get("saleType") == "alternative":
                offer_dict["deal_type"] = "альтернатива"

            nb = o.get("newbuilding") or {}
            if nb.get("name"):
                offer_dict["residential_complex"] = self.clean_text(nb["name"])
            if nb.get("isFromBuilder") or nb.get("isFromDeveloper"):
                offer_dict["is_newbuilding"] = True

            # 6. Геолокация и метро
            geo = o.get("geo") or {}
            coords = geo.get("coordinates") or {}
            if coords.get("lat") and coords.get("lng"):
                offer_dict["latitude"] = self.parse_float(coords["lat"])
                offer_dict["longitude"] = self.parse_float(coords["lng"])
            addr_parts = [self.clean_text(a.get("fullName", "")) for a in (geo.get("address") or []) if isinstance(a, dict)]
            addr_parts = [p for p in addr_parts if p]
            if addr_parts:
                offer_dict["address"] = ", ".join(addr_parts)
            undergrounds = geo.get("undergrounds") or []
            if undergrounds:
                u0 = undergrounds[0]
                if u0.get("name"):
                    offer_dict["metro_station"] = self.clean_text(u0["name"])
                if u0.get("travelTime") is not None:
                    offer_dict["metro_time_min"] = self.parse_int(u0["travelTime"])
                tr_t = (u0.get("travelType") or "").lower()
                if tr_t == "walk":
                    offer_dict["metro_transport_type"] = "пешком"
                elif tr_t:
                    offer_dict["metro_transport_type"] = "транспорт"

            # 7. Описание, фото, планировка, продавец, дата
            if o.get("description"):
                offer_dict["description"] = self.clean_text(o["description"])

            photos = o.get("photos") or []
            if photos:
                offer_dict["photos_count"] = len(photos)
            offer_dict["has_floor_plan"] = bool(
                o.get("cianLayouts") or any(isinstance(p, dict) and p.get("isCianLayout") for p in photos)
            )

            if o.get("isByHomeowner"):
                offer_dict["seller_type"] = "собственник"
                offer_dict["seller_name"] = self.clean_text(agent.get("name") or "") or None
            elif agent.get("isDeveloper"):
                offer_dict["seller_type"] = "застройщик"
                offer_dict["seller_name"] = self.clean_text(agent.get("companyName") or agent.get("name") or "") or None
            elif agent.get("accountType") == "agency" or (
                agent.get("companyName") and agent.get("companyName") != agent.get("name")
            ):
                offer_dict["seller_type"] = "агентство"
                offer_dict["seller_name"] = self.clean_text(agent.get("companyName") or agent.get("name") or "") or None
            elif agent.get("name"):
                offer_dict["seller_type"] = "частный риелтор"
                offer_dict["seller_name"] = self.clean_text(agent["name"])

            if o.get("publicationDate"):
                try:
                    ts = int(o["publicationDate"])
                    offer_dict["publication_date"] = datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d")
                except Exception:
                    pass

            views_str = stats.get("totalViewsFormattedString") or ""
            m_v = re.search(r"(\d+)\s*просмотр", views_str)
            if m_v:
                offer_dict["views_count"] = int(m_v.group(1))

            # 8. Все сгруппированные характеристики и фактоиды в raw_parameters
            for grp in offer_data.get("features") or []:
                if not isinstance(grp, dict):
                    continue
                for feat in grp.get("features") or []:
                    if isinstance(feat, dict):
                        lbl = self.clean_text(feat.get("label", "")).lower()
                        val = self.clean_text(feat.get("value", ""))
                        if lbl and val:
                            raw_specs[lbl] = val

            for fct in offer_data.get("factoids") or []:
                if isinstance(fct, dict):
                    lbl = self.clean_text(fct.get("title", "")).lower()
                    val = self.clean_text(fct.get("value", ""))
                    if lbl and val and lbl not in raw_specs:
                        raw_specs[lbl] = val

        # 9. DOM-фоллбэк
        if not offer_dict.get("title"):
            try:
                t_el = driver.find_elements(By.XPATH, "//div[@data-name='OfferTitleNew'] | //h1")
                if t_el:
                    offer_dict["title"] = self.clean_text(t_el[0].text)
            except Exception:
                pass

        for k, v in self.extract_dom_params(driver).items():
            if k not in raw_specs:
                raw_specs[k] = v

        # 10. Унифицированный маппинг raw_parameters
        mapped_keys: Set[str] = set()
        for label, val in raw_specs.items():
            if self.map_spec_pair(offer_dict, label, val):
                mapped_keys.add(label)

        return self.finalize_offer(offer_dict, raw_specs, mapped_keys)
