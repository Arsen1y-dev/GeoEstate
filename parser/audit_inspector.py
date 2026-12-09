"""
Модуль аудита и верификации полноты данных (Data Completeness & Heterogeneity Inspector).

Выполняет сквозную проверку качества и гетерогенности спарсенных объектов недвижимости:
1. Верификация нулевой потери данных (проверка raw_parameters и unmapped_parameters).
2. Межсайтовый аудит (Яндекс vs Авито vs Циан): различие наборов атрибутов и unmapped ключей.
3. Внутрисайтовый аудит неоднородности квартир (вторичка vs новостройка vs студия/апартаменты vs доля).
4. Контроль качества извлечения (отлов рекламных/SEO-заглушек в описании, пропусков координат/цен).
5. Расчет коэффициента покрытия (completeness_score) и генерация детального QA-отчета.
"""

from __future__ import annotations

import json
import logging
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

import pandas as pd

from parser.schema import RealEstateOffer

logger = logging.getLogger("AuditInspector")

_POLLUTED_DESC_MARKERS = (
    "выберите профессионального помощника в сделках с недвижимостью",
    "характеристики, описание и фото объекта id",
)

TRACKED_FIELDS: List[Tuple[str, str]] = [
    ("price", "Стоимость объекта"),
    ("price_per_m2", "Цена за квадратный метр"),
    ("area_total", "Общая площадь"),
    ("area_living", "Жилая площадь"),
    ("area_kitchen", "Площадь кухни"),
    ("rooms", "Количество комнат"),
    ("floor", "Этаж расположения"),
    ("floors_total", "Этажность дома"),
    ("building_year", "Год постройки"),
    ("building_type", "Тип дома"),
    ("ceiling_height", "Высота потолков"),
    ("renovation", "Ремонт / отделка"),
    ("bathroom_type", "Тип санузла"),
    ("balcony_type", "Балкон / лоджия"),
    ("windows_view", "Вид из окон"),
    ("has_elevator", "Наличие лифта"),
    ("parking_type", "Тип парковки"),
    ("residential_complex", "ЖК / новостройка"),
    ("developer", "Застройщик"),
    ("deal_type", "Вид сделки"),
    ("seller_name", "Продавец"),
    ("seller_type", "Тип продавца"),
    ("photos_count", "Количество фото"),
    ("latitude", "Широта"),
    ("longitude", "Долгота"),
    ("metro_station", "Станция метро"),
    ("metro_time_min", "Время до метро (мин)"),
    ("description", "Полный текст описания (NLP)"),
]


def _is_filled(val: Any) -> bool:
    if val is None:
        return False
    if isinstance(val, float) and pd.isna(val):
        return False
    s = str(val).strip()
    return s != "" and s.lower() != "nan" and s.lower() != "none"


def _classify_segment(item: Dict[str, Any]) -> str:
    if item.get("is_share") in (True, "True", "true", 1):
        return "доля в квартире"
    if item.get("is_studio") in (True, "True", "true", 1) or item.get("is_apartments") in (True, "True", "true", 1):
        return "студия / апартаменты"
    if item.get("is_newbuilding") in (True, "True", "true", 1):
        return "новостройка"
    if item.get("is_newbuilding") in (False, "False", "false", 0):
        return "вторичка"
    return "не классифицировано"


@dataclass
class AuditReport:
    total_offers: int = 0
    offers_by_source: Dict[str, int] = field(default_factory=dict)
    offers_by_city: Dict[str, int] = field(default_factory=dict)

    # Общие метрики объема характеристик
    avg_page_specs: float = 0.0
    min_page_specs: int = 0
    max_page_specs: int = 0
    median_page_specs: float = 0.0

    # Общие метрики покрытия
    avg_completeness: float = 0.0
    median_completeness: float = 0.0
    pct_full_coverage: float = 0.0

    # Заполненность ключевых признаков (%)
    field_coverage_pct: Dict[str, float] = field(default_factory=dict)

    # Топ незамапленных параметров (общий и по сайтам)
    top_unmapped_keys: List[Tuple[str, int, float]] = field(default_factory=list)
    source_stats: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    segment_stats: Dict[str, Dict[str, Any]] = field(default_factory=dict)

    # Аномалии и контроль качества
    missing_critical_count: int = 0
    offers_with_zero_specs: int = 0
    polluted_descriptions_count: int = 0
    shares_count: int = 0
    anomalies_sample: List[Dict[str, Any]] = field(default_factory=list)

    def to_markdown(self) -> str:
        """Формирует структурированный отчет в формате Markdown."""
        lines = [
            "# 📋 Отчет аудита полноты данных и гетерогенности карточек",
            "",
            f"- **Всего проинспектировано объявлений:** `{self.total_offers}`",
            f"- **Распределение по источникам:** {', '.join(f'`{k}`: {v}' for k, v in self.offers_by_source.items())}",
            f"- **Распределение по городам:** {', '.join(f'`{k}`: {v}' for k, v in self.offers_by_city.items())}",
            "",
            "## 1. Гетерогенность объема характеристик на разных сайтах и квартирах",
            "> На разных площадках и у разных квартир присутствует разный набор характеристик — ниже сводка разброса и полноты захвата (`Completeness Score`).",
            f"- **Минимум параметров на квартиру:** `{self.min_page_specs}`",
            f"- **Максимум параметров на квартиру:** `{self.max_page_specs}`",
            f"- **Среднее параметров на страницу:** `{self.avg_page_specs:.1f}` (медиана: `{self.median_page_specs:.1f}`)",
            f"- **Средний Completeness Score:** `{self.avg_completeness * 100:.2f}%` (медиана: `{self.median_completeness * 100:.2f}%`)",
            f"- **Доля карточек со 100% захватом найденных полей:** `{self.pct_full_coverage:.1f}%`",
            "",
            "### 1.1. Сравнение по площадкам (Яндекс / Авито / Циан)",
            "| Источник | Лотов | Мин/Мед/Макс параметров | Средний Completeness | 100% захват |",
            "|---|:---:|:---:|:---:|:---:|",
        ]
        for src, st in sorted(self.source_stats.items()):
            lines.append(
                f"| `{src}` | {st['count']} | {st['min_specs']} / {st['median_specs']:.1f} / {st['max_specs']} "
                f"| {st['avg_completeness'] * 100:.1f}% | {st['pct_full']:.1f}% |"
            )

        lines.extend([
            "",
            "### 1.2. Сравнение по типам квартир (внутрисайтовая неоднородность)",
            "| Сегмент квартиры | Лотов | Мин/Мед/Макс параметров | Средний Completeness |",
            "|---|:---:|:---:|:---:|",
        ])
        for seg, st in sorted(self.segment_stats.items()):
            lines.append(
                f"| {seg} | {st['count']} | {st['min_specs']} / {st['median_specs']:.1f} / {st['max_specs']} "
                f"| {st['avg_completeness'] * 100:.1f}% |"
            )

        lines.extend([
            "",
            "## 2. Заполненность ключевых атрибутов (%) — сводно и по источникам",
        ])
        src_keys = sorted(self.source_stats.keys())
        header = "| Признак | Описание | Всего (%) | " + " | ".join(f"`{s}` (%)" for s in src_keys) + " |"
        sep = "|---|---|:---:|" + ":---:|" * len(src_keys)
        lines.extend([header, sep])

        for k, label in TRACKED_FIELDS:
            pct = self.field_coverage_pct.get(k, 0.0)
            status_emoji = "🟢" if pct >= 80 else ("🟡" if pct >= 40 else "🔴")
            src_cells = " | ".join(
                f"{self.source_stats[s]['field_coverage_pct'].get(k, 0.0):.1f}%" for s in src_keys
            )
            lines.append(f"| `{k}` | {label} | {status_emoji} {pct:.1f}% | {src_cells} |")

        lines.extend([
            "",
            "## 3. Топ незамапленных параметров (Unmapped Keys)",
            "> Свойства, обнаруженные на страницах и сохраненные в `raw_parameters`, но пока не вынесенные в отдельные колонки схемы:",
            "| Параметр (из raw_parameters) | Количество квартир | Доля выборки (%) | Рекомендация |",
            "|---|:---:|:---:|---|",
        ])
        if self.top_unmapped_keys:
            for key, count, pct in self.top_unmapped_keys[:20]:
                rec = "⚠️ Добавить в схему/маппер" if pct >= 3.0 else "ℹ️ Оставить в raw_parameters"
                lines.append(f"| `{key}` | {count} | {pct:.1f}% | {rec} |")
        else:
            lines.append("| *Все обнаруженные параметры успешно замаплены!* | — | — | — |")

        for src in src_keys:
            unmapped_src = self.source_stats[src].get("top_unmapped") or []
            if unmapped_src:
                lines.append(f"\n**Незамапленные на `{src}`:** " + ", ".join(f"`{k}` ({c})" for k, c, _ in unmapped_src[:10]))

        lines.extend([
            "",
            "## 4. Контроль качества и аномалий сбора",
            f"- Карточек без характеристик (`page_specs_count == 0`): `{self.offers_with_zero_specs}`",
            f"- Карточек с отсутствием критических полей (цена/площадь/координаты): `{self.missing_critical_count}`",
            f"- Подозрительных SEO/баннерных описаний: `{self.polluted_descriptions_count}`",
            f"- Обнаружено долей в квартирах (`is_share=True`): `{self.shares_count}`",
        ])

        if self.anomalies_sample:
            lines.extend([
                "",
                "### Примеры карточек с отклонениями:",
                "```json",
                json.dumps(self.anomalies_sample[:5], indent=2, ensure_ascii=False),
                "```",
            ])

        return "\n".join(lines)


class AuditInspector:
    """Инспектор полноты данных и разнородности карточек объявлений."""

    @staticmethod
    def _compute_group_stats(items: List[Dict[str, Any]]) -> Dict[str, Any]:
        total = len(items)
        specs_counts = [int(it.get("page_specs_count") or len(it.get("raw_parameters", {}))) for it in items]
        comps = [float(it.get("completeness_score") or 0.0) for it in items]
        s_specs = pd.Series(specs_counts)
        s_comp = pd.Series(comps)

        cov: Dict[str, float] = {}
        for fld, _ in TRACKED_FIELDS:
            cnt = sum(1 for it in items if _is_filled(it.get(fld)))
            cov[fld] = round((cnt / total) * 100.0, 2) if total else 0.0

        unm_cnt: Counter[str] = Counter()
        for it in items:
            unm = it.get("unmapped_parameters") or {}
            if isinstance(unm, dict):
                for k in unm.keys():
                    unm_cnt[str(k).strip().lower()] += 1

        return {
            "count": total,
            "min_specs": int(s_specs.min()) if not s_specs.empty else 0,
            "max_specs": int(s_specs.max()) if not s_specs.empty else 0,
            "median_specs": round(float(s_specs.median()), 2) if not s_specs.empty else 0.0,
            "avg_specs": round(float(s_specs.mean()), 2) if not s_specs.empty else 0.0,
            "avg_completeness": round(float(s_comp.mean()), 4) if not s_comp.empty else 0.0,
            "pct_full": round(sum(1 for c in comps if c >= 0.999) / total * 100.0, 2) if total else 0.0,
            "field_coverage_pct": cov,
            "top_unmapped": [(k, c, round(c / total * 100.0, 2)) for k, c in unm_cnt.most_common(15)],
        }

    @staticmethod
    def inspect(offers: List[Union[RealEstateOffer, Dict[str, Any]]]) -> AuditReport:
        if not offers:
            return AuditReport()

        normalized: List[Dict[str, Any]] = []
        for o in offers:
            if isinstance(o, RealEstateOffer):
                normalized.append(o.model_dump())
            elif isinstance(o, dict):
                item = dict(o)
                for json_col in ("raw_parameters", "unmapped_parameters"):
                    if isinstance(item.get(json_col), str):
                        try:
                            item[json_col] = json.loads(item[json_col])
                        except Exception:
                            item[json_col] = {}
                normalized.append(item)

        total = len(normalized)
        sources_cnt = Counter(str(item.get("source") or "unknown") for item in normalized)
        cities_cnt = Counter(str(item.get("city") or "unknown") for item in normalized)

        page_specs = [int(item.get("page_specs_count") or len(item.get("raw_parameters", {}))) for item in normalized]
        completenesses = [float(item.get("completeness_score") or 0.0) for item in normalized]
        series_specs = pd.Series(page_specs)
        series_comp = pd.Series(completenesses)

        # Общее покрытие полей
        field_coverage: Dict[str, float] = {}
        for fld, _ in TRACKED_FIELDS:
            cnt = sum(1 for item in normalized if _is_filled(item.get(fld)))
            field_coverage[fld] = round((cnt / total) * 100.0, 2)

        # Группировка по источникам и сегментам квартир
        by_source: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        by_segment: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        for item in normalized:
            by_source[str(item.get("source") or "unknown")].append(item)
            by_segment[_classify_segment(item)].append(item)

        source_stats = {src: AuditInspector._compute_group_stats(items) for src, items in by_source.items()}
        segment_stats = {seg: AuditInspector._compute_group_stats(items) for seg, items in by_segment.items()}

        # Общие unmapped ключи
        unmapped_counter: Counter[str] = Counter()
        for item in normalized:
            unmapped = item.get("unmapped_parameters") or {}
            if isinstance(unmapped, dict):
                for k in unmapped.keys():
                    unmapped_counter[str(k).strip().lower()] += 1
        top_unmapped = [(k, cnt, round((cnt / total) * 100.0, 2)) for k, cnt in unmapped_counter.most_common(30)]

        # Аномалии и проверка качества
        missing_crit = 0
        zero_specs = 0
        polluted_desc = 0
        shares = 0
        anomalies: List[Dict[str, Any]] = []

        for item in normalized:
            reasons = []
            price_val = item.get("price")
            area_val = item.get("area_total")
            if not _is_filled(price_val) or float(price_val) <= 0:
                reasons.append("no_price")
            if not _is_filled(area_val) or float(area_val) <= 0:
                reasons.append("no_area")
            if not _is_filled(item.get("latitude")) or not _is_filled(item.get("longitude")):
                reasons.append("no_coords")

            specs_c = int(item.get("page_specs_count") or len(item.get("raw_parameters", {})))
            if specs_c == 0:
                zero_specs += 1
                reasons.append("zero_specs")

            desc_low = str(item.get("description") or "").lower()
            if desc_low and any(m in desc_low for m in _POLLUTED_DESC_MARKERS):
                polluted_desc += 1
                reasons.append("polluted_description")

            if item.get("is_share") in (True, "True", "true", 1):
                shares += 1

            if reasons:
                missing_crit += 1
                if len(anomalies) < 8:
                    anomalies.append({
                        "offer_id": item.get("offer_id"),
                        "source": item.get("source"),
                        "url": item.get("url"),
                        "reasons": reasons,
                    })

        full_coverage_cnt = sum(1 for c in completenesses if c >= 0.999)

        return AuditReport(
            total_offers=total,
            offers_by_source=dict(sources_cnt),
            offers_by_city=dict(cities_cnt),
            avg_page_specs=round(float(series_specs.mean()), 2) if not series_specs.empty else 0.0,
            min_page_specs=int(series_specs.min()) if not series_specs.empty else 0,
            max_page_specs=int(series_specs.max()) if not series_specs.empty else 0,
            median_page_specs=round(float(series_specs.median()), 2) if not series_specs.empty else 0.0,
            avg_completeness=round(float(series_comp.mean()), 4) if not series_comp.empty else 0.0,
            median_completeness=round(float(series_comp.median()), 4) if not series_comp.empty else 0.0,
            pct_full_coverage=round((full_coverage_cnt / total) * 100.0, 2) if total > 0 else 0.0,
            field_coverage_pct=field_coverage,
            top_unmapped_keys=top_unmapped,
            source_stats=source_stats,
            segment_stats=segment_stats,
            missing_critical_count=missing_crit,
            offers_with_zero_specs=zero_specs,
            polluted_descriptions_count=polluted_desc,
            shares_count=shares,
            anomalies_sample=anomalies,
        )

    @classmethod
    def inspect_file(cls, file_path: Union[str, Path]) -> AuditReport:
        p = Path(file_path)
        if not p.exists():
            raise FileNotFoundError(f"Файл {p} не найден")

        if p.suffix == ".csv":
            df = pd.read_csv(p, low_memory=False)
            records = df.to_dict(orient="records")
            return cls.inspect(records)
        if p.suffix in (".json", ".jsonl"):
            with open(p, "r", encoding="utf-8") as f:
                if p.suffix == ".jsonl":
                    records = [json.loads(line) for line in f if line.strip()]
                else:
                    data = json.load(f)
                    records = data if isinstance(data, list) else [data]
            return cls.inspect(records)
        raise ValueError(f"Неподдерживаемый формат: {p.suffix}")
