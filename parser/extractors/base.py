"""
Базовый класс экстрактора детальной информации об объектах недвижимости.
Обеспечивает единую очистку данных, унифицированный маппинг разнородных параметров
с разных площадок, вычисление гео-дистанций и расчет метрик полноты сбора (Completeness Score).
"""

from __future__ import annotations

import html
import math
import re
import time
from abc import ABC, abstractmethod
from typing import Any, Dict, Iterable, Optional, Set, Tuple

from selenium.webdriver.common.by import By

from parser.schema import RealEstateOffer, describes_fractional_sale


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Вычисляет расстояние между двумя координатами по формуле гаверсинусов (в км)."""
    r = 6371.0
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2.0) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2.0) ** 2
    a = min(1.0, max(0.0, a))
    return round(2.0 * r * math.atan2(math.sqrt(a), math.sqrt(1.0 - a)), 2)


# Константы-маркеры для унифицированного маппинга признаков
APPLIANCE_KEYWORDS = (
    "стиральная машина", "стиральн", "кондиционер", "посудомойка", "посудомо",
    "встроенная техника", "холодильник", "бытовая техника", "телевизор",
    "плита", "духовой шкаф", "микроволнов", "техник",
)

HOUSING_CLASS_VALUES = (
    "элитный", "премиум", "бизнес+", "бизнес", "комфорт+", "комфорт", "эконом", "стандарт",
)


class BaseExtractor(ABC):
    """Абстрактный класс экстрактора карточки объявления."""

    def __init__(self, city_slug: str, center_lat: float, center_lng: float):
        self.city_slug = city_slug
        self.center_lat = center_lat
        self.center_lng = center_lng

    @abstractmethod
    def extract(self, driver, url: str) -> Optional[RealEstateOffer]:
        """Извлекает полный структурированный объект RealEstateOffer со страницы объявления."""
        pass

    @staticmethod
    def wait_for_any_xpath(driver, xpaths: Iterable[str], timeout: float = 8.0) -> bool:
        """
        Ожидает появления хотя бы одного элемента из списка XPath при eager-загрузке.
        """
        deadline = time.time() + timeout
        xpath_list = list(xpaths)
        while time.time() < deadline:
            for xp in xpath_list:
                try:
                    els = driver.find_elements(By.XPATH, xp)
                    if els:
                        return True
                except Exception:
                    continue
            time.sleep(0.10)
        return False

    @staticmethod
    def clean_text(text: Optional[str]) -> str:
        """Очищает строку от HTML-сущностей, неразрывных пробелов и лишних переносов."""
        if not text:
            return ""
        s = html.unescape(str(text))
        s = s.replace("\xa0", " ").replace("\u200b", "").replace("\u2060", "")
        s = re.sub(r"\s+", " ", s)
        return s.strip()

    @staticmethod
    def clean_html_description(raw_html_or_text: Optional[str]) -> str:
        """Преобразует HTML-описание (например, из JSON Авито) в чистый связный текст."""
        if not raw_html_or_text:
            return ""
        text = str(raw_html_or_text)
        text = re.sub(r"<\s*br\s*/?\s*>", "\n", text, flags=re.IGNORECASE)
        text = re.sub(r"</\s*(?:p|div|li|h\d)\s*>", "\n", text, flags=re.IGNORECASE)
        text = re.sub(r"<[^>]+>", " ", text)
        text = html.unescape(text).replace("\xa0", " ").replace("\u200b", "")
        lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in text.splitlines()]
        cleaned = "\n".join(ln for ln in lines if ln)
        return cleaned.strip()

    @staticmethod
    def parse_float(text: Any) -> Optional[float]:
        """Извлекает первое вещественное число из текста."""
        if text is None or isinstance(text, bool):
            return None
        if isinstance(text, (int, float)):
            return float(text)
        cleaned = str(text).replace("\xa0", " ").replace(" ", "").replace(",", ".")
        match = re.search(r"[-+]?\d*\.?\d+", cleaned)
        if match:
            try:
                return float(match.group(0))
            except ValueError:
                return None
        return None

    @staticmethod
    def parse_int(text: Any) -> Optional[int]:
        """Извлекает первое целое число из текста."""
        if text is None or isinstance(text, bool):
            return None
        if isinstance(text, int):
            return text
        if isinstance(text, float):
            return int(text)
        cleaned = str(text).replace("\xa0", " ").replace(" ", "")
        match = re.search(r"\d+", cleaned)
        if match:
            try:
                return int(match.group(0))
            except ValueError:
                return None
        return None

    @staticmethod
    def parse_floor_and_total(text: str) -> Tuple[Optional[int], Optional[int]]:
        """Парсит этаж и общую этажность из строк вида '5 из 16', '5/16', '5 этаж'."""
        if not text:
            return None, None
        cleaned = BaseExtractor.clean_text(str(text))
        m = re.search(r"(\d+)\s*(?:из|/)\s*(\d+)", cleaned, re.IGNORECASE)
        if m:
            return int(m.group(1)), int(m.group(2))
        m2 = re.search(r"(\d+)\s*этаж", cleaned, re.IGNORECASE)
        if m2:
            return int(m2.group(1)), None
        m3 = re.search(r"^(\d+)$", cleaned.strip())
        if m3:
            return int(m3.group(1)), None
        return None, None

    @staticmethod
    def parse_rooms_from_text(text: Optional[str]) -> Tuple[Optional[int], bool]:
        """Извлекает число комнат и флаг студии из строки."""
        if not text:
            return None, False
        low = text.lower()
        if "студ" in low:
            return 0, True
        m = re.search(r"(\d+)\s*[-\s]*(?:комнат|к\.|комн)", low)
        if m:
            return int(m.group(1)), False
        return None, False

    @staticmethod
    def normalize_building_type(text: str) -> str:
        low = text.lower()
        if "монолит" in low and "кирпич" in low:
            return "кирпично-монолитный"
        if "монолит" in low:
            return "монолитный"
        if "кирпич" in low:
            return "кирпичный"
        if "панел" in low:
            return "панельный"
        if "блоч" in low:
            return "блочный"
        if "дерев" in low:
            return "деревянный"
        if "сталин" in low:
            return "сталинский"
        return text

    @staticmethod
    def normalize_parking(text: str) -> str:
        low = text.lower()
        if "нет" in low and "парк" in low:
            return "нет"
        if "подзем" in low:
            return "подземная"
        if "многоуровн" in low:
            return "многоуровневая"
        if "закрыт" in low or "шлагбаум" in low:
            return "закрытая во дворе"
        if "открыт" in low or "назем" in low:
            return "открытая во дворе"
        return text

    @staticmethod
    def normalize_bathroom(text: str) -> str:
        low = text.lower()
        has_razd = "раздельн" in low
        has_sovm = "совмещ" in low or "совместн" in low
        if has_razd and has_sovm:
            return "несколько (совмещенный и раздельный)"
        if "нескольк" in low or re.search(r"\b[2-9]\b", low):
            return "несколько"
        if has_razd:
            return "раздельный"
        if has_sovm:
            return "совмещенный"
        return text

    @staticmethod
    def normalize_windows(text: str) -> str:
        low = text.lower()
        has_dvor = "во двор" in low
        has_ul = "на улиц" in low
        has_sun = "солнеч" in low
        has_pan = "панорам" in low
        if has_dvor and has_ul:
            return "во двор и на улицу"
        if has_dvor and has_sun:
            return "во двор, на солнечную сторону"
        if has_dvor:
            return "во двор"
        if has_ul:
            return "на улицу"
        if has_pan:
            return "панорамный"
        cleaned = re.sub(r"^вид\s+из\s+окон\s*[—–-]?\s*", "", text, flags=re.IGNORECASE).strip()
        return cleaned or text

    @staticmethod
    def normalize_balcony(text: str) -> str:
        low = text.strip().lower()
        if low in ("лоджия", "1 лоджия"):
            return "Лоджия"
        if low in ("балкон", "1 балкон"):
            return "Балкон"
        if low in ("балкон и лоджия", "балкон, лоджия", "лоджия и балкон"):
            return "Балкон и лоджия"
        if low in ("две лоджии", "2 лоджии"):
            return "Две лоджии"
        if low in ("два балкона", "2 балкона"):
            return "Два балкона"
        if low in ("три балкона", "3 балкона"):
            return "Три балкона"
        return text.strip()

    @staticmethod
    def normalize_renovation(text: str) -> str:
        cleaned = re.sub(r"^(?:отделка|ремонт)\s*[—–:-]?\s*", "", text, flags=re.IGNORECASE).strip()
        low = cleaned.lower()
        if low in ("косметический", "косметический ремонт"):
            return "косметический ремонт"
        if low in ("евро", "евроремонт"):
            return "евроремонт"
        if low in ("дизайнерский", "дизайнерский ремонт"):
            return "дизайнерский ремонт"
        if low in ("требует ремонта", "требуется ремонт", "без ремонта"):
            return "требуется ремонт"
        return cleaned or text.strip()

    @staticmethod
    def normalize_sale_method(text: str) -> str:
        low = text.strip().lower()
        if low in ("свободная", "свободная продажа"):
            return "свободная продажа"
        if low in ("альтернативная", "альтернатива"):
            return "альтернатива"
        if low in ("дду по фз 214", "214 фз", "фз-214", "фз 214"):
            return "214 ФЗ"
        return text.strip()

    @staticmethod
    def normalize_yard(text: str) -> Optional[str]:
        parts = [p.strip() for p in text.split(";") if p.strip()]
        clean_parts = []
        for p in parts:
            low = p.lower()
            if low.startswith("застройщик"):
                continue
            if low == "закрытая территория":
                p = "Закрытая территория"
            elif low == "закрытой территории нет":
                p = "Закрытой территории нет"
            if p and p.lower() not in [cp.lower() for cp in clean_parts]:
                clean_parts.append(p)
        return "; ".join(clean_parts) if clean_parts else None

    @staticmethod
    def normalize_completion_term(text: str) -> str:
        t = text.strip()
        t = re.sub(
            r"^(?:элитный|премиум|бизнес\+|бизнес|комфорт\+|комфорт|эконом|стандарт)\s+",
            "",
            t,
            flags=re.IGNORECASE,
        ).strip()
        t = re.sub(r"^срок\s+сдачи\s*[:—–-]?\s*", "", t, flags=re.IGNORECASE).strip()
        t = re.sub(r"\s+есть\s+сданные.*$", "", t, flags=re.IGNORECASE).strip()
        t = re.sub(r"\s+рассрочк\w*.*$", "", t, flags=re.IGNORECASE).strip()
        return t or text.strip()

    def map_spec_pair(
        self,
        offer_dict: Dict[str, Any],
        label: str,
        val: str,
    ) -> bool:
        """
        Унифицированный маппер пары (label -> val) в поля RealEstateOffer.
        Возвращает True, если параметр распознан и учтён в типизированной схеме.
        """
        lbl = self.clean_text(label).lower()
        val_clean = self.clean_text(val)
        val_lower = val_clean.lower()
        combined = f"{lbl} {val_lower}".strip()

        # 0. Явное указание застройщика — обрабатываем первым, чтобы слова в названии
        # компании («Технолоджис», «Фонд развития территорий», «Петродворцовая»)
        # не перехватывались подстрочными правилами для балкона / двора / отделки.
        if "застройщик" in lbl and "от застройщика" not in lbl:
            dev = re.sub(r"^застройщик(?:и)?[:\s]*", "", val_clean, flags=re.IGNORECASE).strip()
            if dev and not offer_dict.get("developer"):
                offer_dict["developer"] = dev
            return True

        # 1. Идентификация студии / апартаментов / доли / комнат
        if lbl in ("количество комнат", "комнат") or (
            "количество комнат" in lbl
        ):
            if "студ" in val_lower:
                offer_dict["is_studio"] = True
                offer_dict["rooms"] = 0
            elif "свободн" in val_lower:
                offer_dict["is_free_layout"] = True
            else:
                r = self.parse_int(val_clean)
                if r is not None:
                    offer_dict["rooms"] = r
            return True

        if "тип комнат" in lbl:
            if not offer_dict.get("room_type"):
                offer_dict["room_type"] = val_clean
            return True

        if re.search(r"^в\s+\d+-?к\.?\s+квартир", lbl):
            r = self.parse_int(val_clean)
            if r is not None and offer_dict.get("rooms") is None:
                offer_dict["rooms"] = r
            note = f"{val_clean} ({lbl})".strip()
            existing = offer_dict.get("additional_features")
            if not existing:
                offer_dict["additional_features"] = note
            elif note.lower() not in existing.lower():
                offer_dict["additional_features"] = f"{existing}; {note}"
            return True

        if "размер доли" in lbl or "продажа доли" in val_lower:
            offer_dict["is_share"] = True
            if "условия продажи" in lbl and not offer_dict.get("deal_type"):
                offer_dict["deal_type"] = val_clean
            return True

        # 2. Площади
        if (
            lbl in ("общая", "общая площадь", "площадь")
            or ("общая" in lbl and "площадь" in lbl)
        ) and "жилая" not in lbl and "кухн" not in lbl and "комнат" not in lbl:
            a = self.parse_float(val_clean)
            if a and not offer_dict.get("area_total"):
                offer_dict["area_total"] = a
            return True

        if lbl in ("жилая", "жилая площадь") or "жилая площадь" in lbl:
            a = self.parse_float(val_clean)
            if a and not offer_dict.get("area_living"):
                offer_dict["area_living"] = a
            return True

        if lbl in ("кухня", "площадь кухни") or "площадь кухни" in lbl:
            a = self.parse_float(val_clean)
            if a and not offer_dict.get("area_kitchen"):
                offer_dict["area_kitchen"] = a
            return True

        if "площади комнат" in lbl or "площадь комнат" in lbl:
            if not offer_dict.get("room_areas"):
                offer_dict["room_areas"] = val_clean
            return True

        # Голые площади комнат на Яндексе вида "17 м² 12 м²", "9,7 м²" или "14 м² каждая комната"
        if "каждая комната" in lbl or (
            lbl == val_lower and re.fullmatch(r"(?:\d+(?:[.,]\d+)?\s*м²\s*)+", val_lower)
        ):
            if not offer_dict.get("room_areas"):
                offer_dict["room_areas"] = val_clean
            return True

        # 3. Этаж / Этажность
        if lbl in ("этаж", "этаж/этажей", "этажность"):
            fl, fl_tot = self.parse_floor_and_total(val_clean)
            if fl is not None and not offer_dict.get("floor"):
                offer_dict["floor"] = fl
            if fl_tot is not None and not offer_dict.get("floors_total"):
                offer_dict["floors_total"] = fl_tot
            return True

        if "этажей в доме" in lbl or lbl == "в доме" or re.fullmatch(r"из\s*\d+", lbl):
            m_fl = re.search(r"из\s*(\d+)", lbl)
            if m_fl:
                fl, _ = self.parse_floor_and_total(val_clean)
                if fl and not offer_dict.get("floor"):
                    offer_dict["floor"] = fl
                if not offer_dict.get("floors_total"):
                    offer_dict["floors_total"] = int(m_fl.group(1))
            else:
                fl_tot = self.parse_int(val_clean)
                if fl_tot and not offer_dict.get("floors_total"):
                    offer_dict["floors_total"] = fl_tot
            return True

        if re.search(r"^(?:от\s+\d+\s+до\s+)?\d+\s+этаж", combined):
            nums = re.findall(r"\d+", combined)
            if nums and not offer_dict.get("floors_total"):
                offer_dict["floors_total"] = int(nums[-1])
            return True

        # 4. Высота потолков
        if "потолк" in lbl or "м потолки" in combined:
            ch = self.parse_float(val_clean)
            if ch and 1.8 <= ch <= 8.0 and not offer_dict.get("ceiling_height"):
                offer_dict["ceiling_height"] = ch
            return True

        # 5. Год постройки / срок сдачи
        if "срок сдачи" in lbl or "срок сдачи" in val_lower:
            if not offer_dict.get("completion_term"):
                term = self.normalize_completion_term(val_clean)
                offer_dict["completion_term"] = term or val_clean
            if "сдан" not in val_lower:
                offer_dict["is_newbuilding"] = True
            return True

        if "год постройки" in lbl or re.search(r"^дом\s+(\d{4})\s*г", combined) or re.search(r"^сдан\s+в\s+(\d{4})", combined):
            yr = self.parse_int(val_clean)
            if yr and 1800 < yr < 2100 and not offer_dict.get("building_year"):
                offer_dict["building_year"] = yr
            return True

        if "реконструкци" in lbl:
            yr = self.parse_int(val_clean)
            if yr and 1800 < yr < 2100 and not offer_dict.get("building_year"):
                offer_dict["building_year"] = yr
            existing = offer_dict.get("additional_features")
            if not existing:
                offer_dict["additional_features"] = val_clean
            elif val_clean.lower() not in existing.lower():
                offer_dict["additional_features"] = f"{existing}; {val_clean}"
            return True

        # 6. Тип дома и серия
        if "тип дома" in lbl or any(k in combined for k in ("монолит", "кирпич", "панел", "блочн", "деревянн")):
            if not offer_dict.get("building_type"):
                offer_dict["building_type"] = self.normalize_building_type(val_clean)
            return True

        if "серия" in lbl or "проект" in lbl or "индивидуальный проект" in combined or "типовой проект" in combined:
            if not offer_dict.get("building_series"):
                offer_dict["building_series"] = (
                    "Индивидуальный проект" if "индивидуальный проект" in combined else val_clean
                )
            return True

        # 7. Ремонт / отделка
        if lbl in ("ремонт", "отделка") or any(
            k in combined
            for k in (
                "дизайнерский ремонт", "евроремонт", "косметический ремонт",
                "без ремонта", "черновая", "предчистовая", "без отделки", "чистовая",
            )
        ):
            if not offer_dict.get("renovation"):
                offer_dict["renovation"] = self.normalize_renovation(val_clean)
            return True

        # 8. Санузел
        if "санузел" in combined or "санузл" in combined or "с/у" in combined:
            if not offer_dict.get("bathroom_type"):
                offer_dict["bathroom_type"] = self.normalize_bathroom(val_clean)
            return True

        # 9. Балкон / лоджия
        if "балкон" in combined or "лоджи" in combined:
            if not offer_dict.get("balcony_type"):
                offer_dict["balcony_type"] = self.normalize_balcony(val_clean)
            return True

        # 10. Окна
        if "вид из окон" in combined or lbl == "окна" or "окна" in lbl:
            if not offer_dict.get("windows_view"):
                offer_dict["windows_view"] = self.normalize_windows(val_clean)
            return True

        # 11. Лифты
        if "пассажирск" in lbl and "лифт" in lbl:
            if "нет" in val_lower or val_lower == "0":
                offer_dict["elevator_passenger_count"] = 0
                if offer_dict.get("has_elevator") is None:
                    offer_dict["has_elevator"] = False
            else:
                cnt = self.parse_int(val_clean) or 1
                offer_dict["elevator_passenger_count"] = cnt
                offer_dict["has_elevator"] = True
            return True

        if "грузов" in lbl and "лифт" in lbl:
            if "нет" in val_lower or val_lower == "0":
                offer_dict["elevator_cargo_count"] = 0
                if offer_dict.get("has_elevator") is None:
                    offer_dict["has_elevator"] = False
            else:
                cnt = self.parse_int(val_clean) or 1
                offer_dict["elevator_cargo_count"] = cnt
                offer_dict["has_elevator"] = True
            return True

        if "лифт" in combined:
            if "нет" in val_lower or "без лифт" in combined or val_lower == "0":
                offer_dict["has_elevator"] = False
            else:
                offer_dict["has_elevator"] = True
                m_p = re.search(r"(\d+)\s*пассажир", combined)
                m_g = re.search(r"(\d+)\s*грузов", combined)
                if m_p:
                    offer_dict["elevator_passenger_count"] = int(m_p.group(1))
                elif "пассажир" in combined:
                    offer_dict["elevator_passenger_count"] = 1
                if m_g:
                    offer_dict["elevator_cargo_count"] = int(m_g.group(1))
                elif "грузов" in combined:
                    offer_dict["elevator_cargo_count"] = 1
            return True

        # 12. Мусоропровод, консьерж, охрана, газ, интернет, аварийность
        if "мусоропровод" in combined:
            offer_dict["has_garbage_chute"] = not ("нет" in combined or "отсутств" in combined)
            return True

        if "консьерж" in combined or "охрана" in combined:
            offer_dict["has_concierge"] = not ("нет" in combined or "отсутств" in combined)
            return True

        if "газ" in combined:
            offer_dict["gas_supply"] = not ("нет" in combined or "отсутств" in combined or "без газа" in combined)
            return True

        if "интернет" in combined:
            offer_dict["has_internet"] = "нет" not in combined
            return True

        if "аварийност" in lbl or "снос" in lbl:
            is_risk = not ("нет" in val_lower or "не аварийн" in val_lower)
            offer_dict["house_emergency"] = is_risk
            if "снос" in lbl and is_risk:
                existing = offer_dict.get("additional_features")
                feat = "запланирован снос"
                if not existing:
                    offer_dict["additional_features"] = feat
                elif feat not in existing.lower():
                    offer_dict["additional_features"] = f"{existing}; {feat}"
            return True

        # 13. Парковка и двор
        if "парковк" in combined or "паркинг" in combined:
            if not offer_dict.get("parking_type"):
                offer_dict["parking_type"] = self.normalize_parking(val_clean)
            return True

        if "двор" in combined or "территория" in combined or "территори" in combined or "детская площадка" in combined or "спортивная площадка" in combined:
            norm_y = self.normalize_yard(val_clean)
            if norm_y:
                existing = offer_dict.get("yard_type")
                if not existing:
                    offer_dict["yard_type"] = norm_y
                elif norm_y.lower() not in existing.lower():
                    offer_dict["yard_type"] = f"{existing}; {norm_y}"
            return True

        # 14. Мебель, техника, теплый пол
        if "мебел" in combined:
            offer_dict["has_furniture"] = "нет" not in val_lower and "мебели нет" not in combined
            return True

        if "теплый пол" in combined or "тёплый пол" in combined:
            offer_dict["warm_floor"] = "нет" not in val_lower
            return True

        if any(k in combined for k in APPLIANCE_KEYWORDS):
            offer_dict["has_appliances"] = "нет" not in val_lower
            return True

        # 15. Инфраструктура дома (подъезды, число квартир, перекрытия, отопление, о подъезде)
        if "подъезд" in lbl and "о подъезде" not in lbl:
            cnt = self.parse_int(val_clean)
            if cnt is not None:
                offer_dict["entrances_count"] = cnt
            return True

        if "о подъезде" in lbl:
            if "мусоропровод" in val_lower:
                offer_dict["has_garbage_chute"] = "нет" not in val_lower
            if "пандус" in val_lower or "колясоч" in val_lower:
                pass
            return True

        if "квартир в доме" in lbl or re.fullmatch(r"\d+\s+квартир\w*", lbl):
            cnt = self.parse_int(val_clean)
            if cnt is not None:
                offer_dict["flats_in_building"] = cnt
            return True

        if "отопление" in lbl:
            if not offer_dict.get("heating"):
                offer_dict["heating"] = val_clean
            return True

        if "перекрыти" in lbl:
            if not offer_dict.get("overlap_type"):
                offer_dict["overlap_type"] = val_clean
            return True

        # 16. Тип жилья / сделка / способ продажи / ипотека / класс / ЖК / застройщик
        if "тип жилья" in lbl:
            if "апартамент" in val_lower:
                offer_dict["is_apartments"] = True
            if "новострой" in val_lower:
                offer_dict["is_newbuilding"] = True
            elif "вторич" in val_lower and offer_dict.get("is_newbuilding") is None:
                offer_dict["is_newbuilding"] = False
            return True

        if "ипотек" in combined:
            offer_dict["has_mortgage"] = "нет" not in combined and "невозмож" not in combined
            if "условия продажи" in lbl and not offer_dict.get("deal_type"):
                offer_dict["deal_type"] = val_clean
            return True

        if "вид сделки" in lbl or "условия сделки" in lbl or "условия продажи" in lbl:
            if not offer_dict.get("deal_type"):
                offer_dict["deal_type"] = val_clean
            if "свобод" in val_lower and not offer_dict.get("sale_method"):
                offer_dict["sale_method"] = "свободная продажа"
            if "доля" in val_lower or "доли" in val_lower:
                offer_dict["is_share"] = True
            return True

        if "способ продажи" in lbl or "тип участия" in lbl or "первичная продажа" in lbl or lbl in ("свободная продажа", "вторичная продажа", "переуступка", "альтернатива", "214 фз", "дду", "жск"):
            if lbl in ("свободная продажа", "дду", "жск", "214 фз") or "способ продажи" in lbl or "тип участия" in lbl or "первичная продажа" in lbl:
                if not offer_dict.get("sale_method"):
                    offer_dict["sale_method"] = self.normalize_sale_method(val_clean)
            else:
                if not offer_dict.get("deal_type"):
                    offer_dict["deal_type"] = val_clean
            if "вторич" in combined and offer_dict.get("is_newbuilding") is None:
                offer_dict["is_newbuilding"] = False
            elif any(k in combined for k in ("первичн", "дду", "214 фз", "жск")):
                offer_dict["is_newbuilding"] = True
            return True

        if lbl == "класс жилья" or val_lower in HOUSING_CLASS_VALUES:
            if not offer_dict.get("housing_class"):
                offer_dict["housing_class"] = val_clean.capitalize()
            return True

        if any(k in lbl for k in ("жк", "новостройк", "комплекс")):
            if not offer_dict.get("residential_complex"):
                offer_dict["residential_complex"] = val_clean
            return True

        if "корпус" in lbl or "строение" in lbl:
            if not offer_dict.get("building_corpus"):
                offer_dict["building_corpus"] = val_clean
            return True

        if lbl == "апартаменты" or "апартаменты" in val_lower:
            offer_dict["is_apartments"] = True
            return True

        # Юридические и планировочные атрибуты Циан (собственники, маткапитал, перепланировка, продажа комнат)
        if any(k in lbl for k in ("несовершеннолетн", "материнск", "перепланировк")):
            feat = f"{label.strip()}: {val_clean}" if val_clean else label.strip()
            existing = offer_dict.get("additional_features")
            if not existing:
                offer_dict["additional_features"] = feat
            elif feat.lower() not in existing.lower():
                offer_dict["additional_features"] = f"{existing}; {feat}"
            return True

        if "комнат в квартире" in lbl or "комнат в продажу" in lbl:
            if "комнат в продажу" in lbl:
                offer_dict["is_share"] = True
            cnt = self.parse_int(val_clean)
            if cnt is not None and "комнат в квартире" in lbl and offer_dict.get("rooms") is None:
                offer_dict["rooms"] = cnt
            feat = f"{label.strip()}: {val_clean}" if val_clean else label.strip()
            existing = offer_dict.get("additional_features")
            if not existing:
                offer_dict["additional_features"] = feat
            elif feat.lower() not in existing.lower():
                offer_dict["additional_features"] = f"{existing}; {feat}"
            return True

        if lbl == "дополнительно" or any(k in combined for k in ("онлайн показ", "сигнализац")) or any(k in lbl for k in ("телефон", "на полу")):
            feat = val_clean if val_clean else label.strip()
            existing = offer_dict.get("additional_features")
            if not existing:
                offer_dict["additional_features"] = feat
            elif feat.lower() not in existing.lower():
                offer_dict["additional_features"] = f"{existing}; {feat}"
            return True

        if "снято" in combined or "устарело" in combined:
            offer_dict["is_closed"] = True
            return True

        # Служебные/информационные бейджи цены/торга/срока сдачи
        if any(k in combined for k in ("₽ за м", "₽/м", "торг", "хорошая цена", "есть сданные", "быстрая продажа")):
            return True

        return False

    def finalize_offer(
        self,
        offer_dict: Dict[str, Any],
        raw_specs: Dict[str, Any],
        mapped_keys: Set[str],
    ) -> RealEstateOffer:
        """
        Финальная сборка объекта:
        - Очистка названия станции метро от склеенных минут
        - Определение студии / апартаментов / пентхауса / доли по заголовку
        - Расчет цены за м² и расстояния до центра
        - Расчет метрик полноты сбора (Completeness Score)
        - Фиксация unmapped параметров (Zero Data Loss)
        """
        title_lower = (offer_dict.get("title") or "").lower()
        if "студ" in title_lower:
            offer_dict["is_studio"] = True
            if offer_dict.get("rooms") is None:
                offer_dict["rooms"] = 0
        if "апарт" in title_lower:
            offer_dict["is_apartments"] = True
        if "пентхаус" in title_lower:
            offer_dict["is_penthouse"] = True
        if "свободн" in title_lower and "планиров" in title_lower:
            offer_dict["is_free_layout"] = True
        if (
            re.search(r"(?:^|\b)дол[яи]\b", title_lower)
            or "/dolya_" in (offer_dict.get("url") or "").lower()
            or describes_fractional_sale(offer_dict.get("description"))
        ):
            offer_dict["is_share"] = True

        # Очистка станции метро от случайно прилипших "10 мин."
        metro_st = offer_dict.get("metro_station")
        if metro_st:
            m_tm = re.search(r"(\d+)\s*мин", metro_st)
            if m_tm and offer_dict.get("metro_time_min") is None:
                offer_dict["metro_time_min"] = int(m_tm.group(1))
            clean_st = re.sub(r"\s*\d+\s*мин\.?.*$", "", metro_st).strip()
            offer_dict["metro_station"] = clean_st or None

        # Консистентность этажности (если в ЖК-чипе меньше этажей, чем этаж квартиры)
        fl = offer_dict.get("floor")
        flt = offer_dict.get("floors_total")
        if fl is not None and flt is not None and fl > flt:
            desc_txt = str(offer_dict.get("description") or "")
            m_desc_fl = re.search(r"(\d+)\s*(?:-?[а-яА-Я]*\s*)?этажн", desc_txt, re.IGNORECASE)
            if m_desc_fl and int(m_desc_fl.group(1)) >= fl:
                offer_dict["floors_total"] = int(m_desc_fl.group(1))
            else:
                offer_dict["floors_total"] = fl

        # Защита от погрешности округления жилой площади между JSON-LD и DOM (<= 0.5 м²)
        al = offer_dict.get("area_living")
        at_val = offer_dict.get("area_total")
        if al is not None and at_val is not None and 0 < (al - at_val) <= 0.5:
            offer_dict["area_living"] = at_val

        # Защита от явных опечаток продавца в общей площади (например "3 м²" у 3-комн. или кухня > общей)
        ak = offer_dict.get("area_kitchen")
        rooms_val = offer_dict.get("rooms")
        if at_val is not None and at_val < 8.0 and (
            (rooms_val is not None and rooms_val >= 2)
            or (ak is not None and ak > at_val)
            or (al is not None and al > at_val)
        ):
            offer_dict["area_total"] = None
            offer_dict["price_per_m2"] = None

        # Расчет цены за м2
        price = offer_dict.get("price")
        area_total = offer_dict.get("area_total")
        if price and area_total and area_total > 0:
            computed_ppm2 = round(price / area_total, 2)
            existing_ppm2 = offer_dict.get("price_per_m2")
            if not existing_ppm2 or abs(existing_ppm2 - computed_ppm2) / max(computed_ppm2, 1.0) > 0.15:
                offer_dict["price_per_m2"] = computed_ppm2

        # Расчет расстояния до центра
        lat = offer_dict.get("latitude")
        lng = offer_dict.get("longitude")
        if lat and lng and self.center_lat and self.center_lng:
            offer_dict["distance_to_center_km"] = haversine_km(
                lat, lng, self.center_lat, self.center_lng
            )

        # Подсчет полноты сбора
        page_specs_count = len(raw_specs)
        mapped_count = len(mapped_keys.intersection(raw_specs.keys()))
        completeness = round(mapped_count / page_specs_count, 4) if page_specs_count > 0 else 0.0

        unmapped = {k: v for k, v in raw_specs.items() if k not in mapped_keys}

        offer_dict["raw_parameters"] = raw_specs
        offer_dict["unmapped_parameters"] = unmapped
        offer_dict["page_specs_count"] = page_specs_count
        offer_dict["mapped_specs_count"] = mapped_count
        offer_dict["completeness_score"] = completeness

        return RealEstateOffer(**offer_dict)
