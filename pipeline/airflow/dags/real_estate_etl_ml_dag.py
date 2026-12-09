"""
Apache Airflow DAG: Регулярный ETL-пайплайн сбора, проверки актуальности,
гео-обогащения (H3 + OSM + NLP), загрузки в ClickHouse и ML-переобучения (CatBoost).

ВКР: «Разработка распределенной программной системы интеллектуальной оценки
и пространственного анализа рынка недвижимости на основе мультимодальных данных».
"""

from __future__ import annotations

import logging
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

import numpy as np
import pandas as pd
from scipy.stats import ks_2samp

# Разрешение корня проекта как при запуске с хоста, так и из /opt/airflow/dags в Docker
def _resolve_project_root() -> Path:
    env_root = os.environ.get("GEOESTATE_PROJECT_ROOT", "").strip()
    if env_root:
        candidate = Path(env_root)
        if (candidate / "parser").exists():
            return candidate
    docker_default = Path("/opt/airflow/project")
    if (docker_default / "parser").exists():
        return docker_default
    here = Path(__file__).resolve()
    for parent in here.parents:
        if (parent / "parser").exists() and (parent / "ml_service").exists():
            return parent
    return Path.cwd()


PROJECT_ROOT = _resolve_project_root()
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from parser.audit_inspector import AuditInspector

# Импорт Airflow (с безопасным fallback для тестовых сред без установленного Apache Airflow)
try:
    from airflow import DAG
    from airflow.models.param import Param
    from airflow.operators.bash import BashOperator
    from airflow.operators.python import PythonOperator, ShortCircuitOperator
    from airflow.utils.task_group import TaskGroup

    AIRFLOW_AVAILABLE = True
except ImportError:
    AIRFLOW_AVAILABLE = False

    class Param:  # type: ignore[no-redef]
        def __init__(self, default: Any = None, **kwargs: Any):
            self.default = default
            self.kwargs = kwargs

    class DAG:  # type: ignore[no-redef]
        _stack: List["DAG"] = []

        def __init__(self, *args: Any, **kwargs: Any):
            self.dag_id = kwargs.get("dag_id", args[0] if args else "mock_dag")
            self.default_args = kwargs.get("default_args", {})
            self.schedule = kwargs.get("schedule")
            self.start_date = kwargs.get("start_date", self.default_args.get("start_date"))
            self.catchup = kwargs.get("catchup", False)
            self.params = kwargs.get("params", {})
            self.tags = kwargs.get("tags", [])
            self.tasks: List[Any] = []
            self.task_dict: Dict[str, Any] = {}

        def __enter__(self) -> "DAG":
            DAG._stack.append(self)
            return self

        def __exit__(self, *args: Any) -> None:
            if DAG._stack and DAG._stack[-1] is self:
                DAG._stack.pop()

    class TaskGroup:  # type: ignore[no-redef]
        _stack: List["TaskGroup"] = []

        def __init__(self, group_id: str, **kwargs: Any):
            self.group_id = group_id
            self.kwargs = kwargs
            self.children: List[Any] = []

        def __enter__(self) -> "TaskGroup":
            TaskGroup._stack.append(self)
            return self

        def __exit__(self, *args: Any) -> None:
            if TaskGroup._stack and TaskGroup._stack[-1] is self:
                TaskGroup._stack.pop()

        def __rshift__(self, other: Any) -> Any:
            return other

    class BaseMockOperator:
        def __init__(self, task_id: str, **kwargs: Any):
            self.raw_task_id = task_id
            prefix = ".".join(g.group_id for g in TaskGroup._stack)
            self.task_id = f"{prefix}.{task_id}" if prefix else task_id
            self.operator_type = self.__class__.__name__
            self.kwargs = kwargs
            for k, v in kwargs.items():
                setattr(self, k, v)
            if DAG._stack:
                dag = DAG._stack[-1]
                dag.tasks.append(self)
                dag.task_dict[self.task_id] = self
            if TaskGroup._stack:
                TaskGroup._stack[-1].children.append(self)

        def __rshift__(self, other: Any) -> Any:
            return other

        def __rrshift__(self, other: Any) -> "BaseMockOperator":
            return self

    class BashOperator(BaseMockOperator):  # type: ignore[no-redef]
        pass

    class PythonOperator(BaseMockOperator):  # type: ignore[no-redef]
        pass

    class ShortCircuitOperator(BaseMockOperator):  # type: ignore[no-redef]
        pass


logger = logging.getLogger("AirflowPipeline")

TARGET_CITIES: Tuple[str, ...] = ("moscow", "spb", "saratov")
CLICKHOUSE_HOST = os.environ.get("CLICKHOUSE_HOST", "clickhouse")
CLICKHOUSE_PORT = int(os.environ.get("CLICKHOUSE_PORT", "8123"))
ML_SERVICE_RELOAD_URL = "http://ml_service:8000/api/v1/reload"


def _extract_runtime_params(kwargs: Dict[str, Any]) -> Dict[str, Any]:
    """Объединяет параметры по умолчанию из DAG params и переопределения из dag_run.conf."""
    merged: Dict[str, Any] = {
        "crawl_enabled": True,
        "cities": list(TARGET_CITIES),
        "crawl_max_pages": 2,
        "crawl_limit": 50,
        "actuality_batch_size": 25,
        "force_retrain": False,
        "psi_threshold": 0.2,
        "ks_alpha": 0.05,
    }
    params = kwargs.get("params") or {}
    if isinstance(params, dict):
        merged.update({k: v for k, v in params.items() if v is not None})

    dag_run = kwargs.get("dag_run")
    conf = getattr(dag_run, "conf", None) if dag_run is not None else kwargs.get("conf")
    if isinstance(conf, dict):
        merged.update({k: v for k, v in conf.items() if v is not None})

    raw_cities = merged.get("cities", list(TARGET_CITIES))
    if isinstance(raw_cities, str):
        merged["cities"] = [c.strip().lower() for c in raw_cities.split(",") if c.strip()]
    elif isinstance(raw_cities, (list, tuple)):
        merged["cities"] = [str(c).strip().lower() for c in raw_cities if str(c).strip()]
    else:
        merged["cities"] = list(TARGET_CITIES)
    return merged


def _is_city_enabled(city: str, runtime_params: Dict[str, Any]) -> bool:
    return city.strip().lower() in set(runtime_params.get("cities", TARGET_CITIES))


def _has_active_host_collector(city: str, project_root: Path = PROJECT_ROOT, max_age_sec: int = 120) -> bool:
    """
    Проверяет признаки активной записи хостовым коллектором (важно при пробросе
    volume между macOS и Linux-контейнером, где fcntl.flock может не синхронизироваться).
    """
    raw_dir = project_root / "data" / "raw" / city
    lock_file = raw_dir / ".collector.lock"
    if not lock_file.exists():
        return False
    now = time.time()
    for fname in ("details.jsonl", "details.csv"):
        fpath = raw_dir / fname
        if fpath.exists():
            try:
                if (now - fpath.stat().st_mtime) <= max_age_sec:
                    return True
            except OSError:
                continue
    return False


# =====================================================================
# 1. Валидация сырых данных через parser.audit_inspector.AuditInspector
# =====================================================================
def validate_raw_data_for_city(
    city: str = "moscow",
    raw_path: Optional[str] = None,
    min_completeness: float = 0.5,
    max_missing_critical_ratio: float = 0.25,
    project_root: Path = PROJECT_ROOT,
) -> Dict[str, Any]:
    """
    Инспектирует сырой датасет города через AuditInspector и проверяет пороги качества:
    непустой объём выборки, покрытие price/area_total/latitude/longitude, а при наличии
    completeness_score — средний score и долю критических пропусков.
    """
    city_key = city.strip().lower()
    if raw_path:
        target = Path(raw_path)
    else:
        jsonl_candidate = project_root / "data" / "raw" / city_key / "details.jsonl"
        csv_candidate = project_root / "data" / "raw" / city_key / "details.csv"
        if jsonl_candidate.exists() and jsonl_candidate.stat().st_size > 0:
            target = jsonl_candidate
        elif csv_candidate.exists() and csv_candidate.stat().st_size > 0:
            target = csv_candidate
        else:
            raise FileNotFoundError(
                f"Сырой файл не найден для города '{city_key}': проверены {jsonl_candidate} и {csv_candidate}"
            )

    if not target.exists():
        raise FileNotFoundError(f"Файл сырых данных не найден: {target}")

    def _load_jsonl_for_audit(jsonl_path: Path) -> List[Dict[str, Any]]:
        import json as _json

        audit_keys = (
            "offer_id", "source", "city", "url", "price", "price_per_m2",
            "area_total", "area_living", "area_kitchen", "rooms", "floor",
            "floors_total", "building_year", "building_type", "ceiling_height",
            "renovation", "bathroom_type", "balcony_type", "windows_view",
            "has_elevator", "parking_type", "residential_complex", "developer",
            "deal_type", "seller_name", "seller_type", "photos_count",
            "latitude", "longitude", "metro_station", "metro_time_min",
            "completeness_score", "page_specs_count", "is_share",
            "is_studio", "is_apartments", "is_newbuilding",
        )
        records: List[Dict[str, Any]] = []
        with open(jsonl_path, "r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                s = line.strip()
                if not s:
                    continue
                try:
                    raw = _json.loads(s)
                except _json.JSONDecodeError:
                    continue
                if not isinstance(raw, dict):
                    continue
                rec = {k: raw.get(k) for k in audit_keys if k in raw}
                if not rec.get("page_specs_count"):
                    rp = raw.get("raw_parameters")
                    if isinstance(rp, dict):
                        rec["page_specs_count"] = len(rp)
                    elif isinstance(rp, str) and rp.strip():
                        try:
                            rec["page_specs_count"] = len(_json.loads(rp))
                        except Exception:
                            rec["page_specs_count"] = 0
                desc = raw.get("description")
                if isinstance(desc, str) and desc.strip():
                    rec["description"] = desc[:300]
                up = raw.get("unmapped_parameters")
                if isinstance(up, dict):
                    rec["unmapped_parameters"] = up
                records.append(rec)
        return records

    if target.suffix == ".jsonl" and target.stat().st_size > 20 * 1024 * 1024:
        report = AuditInspector.inspect(_load_jsonl_for_audit(target))
    else:
        try:
            report = AuditInspector.inspect_file(target)
        except Exception as exc:
            if target.suffix == ".jsonl":
                logger.warning(
                    "[%s] Ошибка чтения %s (%s), безопасная построчная проверка JSONL...",
                    city_key,
                    target,
                    exc,
                )
                report = AuditInspector.inspect(_load_jsonl_for_audit(target))
            else:
                jsonl_fallback = target.with_suffix(".jsonl")
                if target.suffix == ".csv" and jsonl_fallback.exists() and jsonl_fallback.stat().st_size > 0:
                    logger.warning("[%s] Ошибка чтения %s (%s), переход на %s", city_key, target, exc, jsonl_fallback)
                    report = AuditInspector.inspect(_load_jsonl_for_audit(jsonl_fallback))
                    target = jsonl_fallback
                else:
                    raise

    if report.total_offers <= 0:
        raise ValueError(f"[{city_key}] Аудит провален: в {target} 0 объявлений.")

    price_cov = float(report.field_coverage_pct.get("price", 0.0))
    area_cov = float(report.field_coverage_pct.get("area_total", 0.0))
    lat_cov = float(report.field_coverage_pct.get("latitude", 0.0))
    lon_cov = float(report.field_coverage_pct.get("longitude", 0.0))

    if price_cov < 80.0 or area_cov < 80.0 or lat_cov < 70.0 or lon_cov < 70.0:
        raise ValueError(
            f"[{city_key}] Критически низкое покрытие полей в {target}: "
            f"price={price_cov:.1f}%, area_total={area_cov:.1f}%, "
            f"latitude={lat_cov:.1f}%, longitude={lon_cov:.1f}%"
        )

    missing_ratio = report.missing_critical_count / float(report.total_offers)
    # Если файл содержит полноразмерные scraped записи (completeness > 0), проверяем пороги полноты
    if report.avg_completeness > 0.0:
        if report.avg_completeness < min_completeness:
            raise ValueError(
                f"[{city_key}] Средний completeness_score={report.avg_completeness:.3f} "
                f"ниже порога {min_completeness:.3f}"
            )
        if missing_ratio > max_missing_critical_ratio:
            raise ValueError(
                f"[{city_key}] Доля записей с критическими пропусками={missing_ratio:.3f} "
                f"превышает порог {max_missing_critical_ratio:.3f}"
            )

    summary = {
        "status": "valid",
        "city": city_key,
        "file": str(target),
        "total_offers": report.total_offers,
        "avg_completeness": report.avg_completeness,
        "missing_critical_count": report.missing_critical_count,
        "missing_critical_ratio": round(missing_ratio, 4),
        "price_coverage_pct": price_cov,
        "area_coverage_pct": area_cov,
        "latitude_coverage_pct": lat_cov,
        "longitude_coverage_pct": lon_cov,
    }
    logger.info("[%s] AuditInspector OK: %s", city_key, summary)
    return summary


def task_validate_raw_data(city: str = "moscow", raw_path: Optional[str] = None, **kwargs: Any) -> Dict[str, Any]:
    """Airflow callable для валидации сырых данных через AuditInspector."""
    runtime_params = _extract_runtime_params(kwargs)
    if raw_path is None and not _is_city_enabled(city, runtime_params):
        logger.info("[%s] Город исключен из параметра cities=%s — пропуск валидации.", city, runtime_params["cities"])
        return {"status": "skipped_city", "city": city}
    return validate_raw_data_for_city(city=city, raw_path=raw_path)


# =====================================================================
# 2. Трекинг актуальности и жизненного цикла (Lifecycle & Price History)
# =====================================================================
def task_check_actuality(city: str = "moscow", **kwargs: Any) -> Dict[str, Any]:
    """
    Выполняет:
    1) сверку активных offer_id со свежей выдачей ссылок (reconcile_links_actuality),
    2) приоритетный батч-чекер кандидатов инвест-радара и старых лотов (run_priority_actuality_batch),
       никогда не удаляя закрытые квартиры и уважая .collector.lock.
    """
    from parser.actuality_checker import reconcile_links_actuality, run_priority_actuality_batch

    city_key = city.strip().lower()
    runtime_params = _extract_runtime_params(kwargs)
    if not _is_city_enabled(city_key, runtime_params):
        logger.info("[%s] Город исключен из cities=%s — пропуск проверки актуальности.", city_key, runtime_params["cities"])
        return {"status": "skipped_city", "city": city_key}

    reconcile_res = reconcile_links_actuality(
        city=city_key,
        source="yandex",
        dry_run=False,
        raw_dir=PROJECT_ROOT / "data" / "raw" / city_key,
    )
    logger.info(
        "[%s] Сверка ссылок завершена: status=%s, matched=%s, missing_candidates=%s",
        city_key,
        reconcile_res.get("status"),
        reconcile_res.get("matched_active_count"),
        reconcile_res.get("missing_candidate_count"),
    )

    batch_size = int(runtime_params.get("actuality_batch_size", 25))
    if batch_size <= 0:
        return {"status": "reconciled_only", "city": city_key, "reconcile": reconcile_res}

    host_active = _has_active_host_collector(city_key, project_root=PROJECT_ROOT)
    if host_active:
        logger.warning(
            "[%s] Обнаружен активный хостовый коллектор (.collector.lock + свежий mtime); "
            "батч-перепроверка запускается с dry_run=True для защиты от гонки inode.",
            city_key,
        )

    batch_res = run_priority_actuality_batch(
        city=city_key,
        batch_size=batch_size,
        headless=True,
        skip_if_locked=True,
        dry_run=host_active,
        raw_dir=PROJECT_ROOT / "data" / "raw" / city_key,
        models_dir=PROJECT_ROOT / "ml_service" / "models",
    )
    logger.info(
        "[%s] Батч-чекер актуальности завершён: status=%s, checked=%s, closed=%s, price_changed=%s",
        city_key,
        batch_res.get("status"),
        batch_res.get("checked_count"),
        batch_res.get("closed_count"),
        batch_res.get("price_changed_count"),
    )
    return {"status": "ok", "city": city_key, "reconcile": reconcile_res, "batch": batch_res}


# =====================================================================
# 3. Гео- и NLP-обогащение (H3 + OSM + Lifecycle)
# =====================================================================
def task_enrich_features(city: str = "moscow", **kwargs: Any) -> Dict[str, Any]:
    """Запускает pipeline.feature_engineering.enricher.enrich_dataset для выбранного города."""
    from pipeline.feature_engineering.enricher import enrich_dataset

    city_key = city.strip().lower()
    runtime_params = _extract_runtime_params(kwargs)
    if not _is_city_enabled(city_key, runtime_params):
        logger.info("[%s] Город исключен из cities=%s — пропуск обогащения.", city_key, runtime_params["cities"])
        return {"status": "skipped_city", "city": city_key}

    prev_cwd = Path.cwd()
    os.chdir(str(PROJECT_ROOT))
    try:
        df_enriched = enrich_dataset(
            input_path="auto",
            city=city_key,
            output_dir=str(PROJECT_ROOT / "data" / "processed"),
            force_osm_refresh=False,
        )
    finally:
        os.chdir(str(prev_cwd))

    closed_cnt = int((df_enriched["is_closed"] == 1).sum()) if "is_closed" in df_enriched.columns else 0
    result = {
        "status": "ok",
        "city": city_key,
        "rows": int(len(df_enriched)),
        "cols": int(len(df_enriched.columns)),
        "closed_rows_preserved": closed_cnt,
    }
    logger.info("[%s] Обогащение завершено: %s", city_key, result)
    return result


# =====================================================================
# 4. Оценка дрейфа данных (PSI + 2-sample KS-test по price_per_m2)
# =====================================================================
def _clean_positive_array(values: Iterable[float] | np.ndarray | pd.Series) -> np.ndarray:
    arr = np.asarray(values, dtype=float).ravel()
    arr = arr[np.isfinite(arr) & (arr > 0)]
    return arr


def compute_psi(
    reference: Iterable[float] | np.ndarray | pd.Series,
    current: Iterable[float] | np.ndarray | pd.Series,
    bins: Optional[int] = None,
) -> float:
    """Рассчитывает Population Stability Index (PSI) по квантильным бинам эталонного распределения."""
    ref = _clean_positive_array(reference)
    cur = _clean_positive_array(current)
    if len(ref) < 2 or len(cur) < 2:
        return 0.0

    n_bins = int(bins) if bins is not None else min(10, max(4, min(len(ref), len(cur)) // 25))
    quantiles = np.linspace(0.0, 1.0, max(2, n_bins) + 1)
    edges = np.unique(np.quantile(ref, quantiles))
    if len(edges) < 2:
        return 0.0

    edges[0] = -np.inf
    edges[-1] = np.inf

    ref_counts, _ = np.histogram(ref, bins=edges)
    cur_counts, _ = np.histogram(cur, bins=edges)

    ref_pct = np.clip(ref_counts / float(len(ref)), 1e-6, None)
    cur_pct = np.clip(cur_counts / float(len(cur)), 1e-6, None)

    psi_value = float(np.sum((cur_pct - ref_pct) * np.log(cur_pct / ref_pct)))
    return max(0.0, round(psi_value, 6))


def compute_ks_test(
    reference: Iterable[float] | np.ndarray | pd.Series,
    current: Iterable[float] | np.ndarray | pd.Series,
) -> Tuple[float, float]:
    """Выполняет двухвыборочный тест Колмогорова–Смирнова (scipy.stats.ks_2samp)."""
    ref = _clean_positive_array(reference)
    cur = _clean_positive_array(current)
    if len(ref) < 2 or len(cur) < 2:
        return 0.0, 1.0

    res = ks_2samp(ref, cur)
    return round(float(res.statistic), 6), float(res.pvalue)


def evaluate_price_drift(
    reference: Iterable[float] | np.ndarray | pd.Series,
    current: Iterable[float] | np.ndarray | pd.Series,
    psi_threshold: float = 0.2,
    ks_alpha: float = 0.05,
    min_ks_effect_size: float = 0.10,
) -> Dict[str, Any]:
    """
    Оценивает смещение распределения price_per_m2 через PSI и 2-sample KS-test.
    Защита от ложных срабатываний на сверхбольших выборках: KS-дрейф фиксируется при
    (ks_pvalue < ks_alpha и ks_stat >= min_ks_effect_size) либо при psi >= psi_threshold.
    """
    ref = _clean_positive_array(reference)
    cur = _clean_positive_array(current)

    if len(ref) < 5 or len(cur) < 5:
        return {
            "drift_detected": False,
            "psi": 0.0,
            "ks_stat": 0.0,
            "ks_pvalue": 1.0,
            "psi_drifted": False,
            "ks_drifted": False,
            "ref_count": int(len(ref)),
            "cur_count": int(len(cur)),
            "reason": "insufficient_samples",
        }

    psi_val = compute_psi(ref, cur)
    ks_stat, ks_pvalue = compute_ks_test(ref, cur)

    psi_drifted = bool(psi_val >= float(psi_threshold))
    ks_drifted = bool(ks_pvalue < float(ks_alpha) and ks_stat >= float(min_ks_effect_size))
    drift_detected = bool(psi_drifted or ks_drifted)

    return {
        "drift_detected": drift_detected,
        "psi": psi_val,
        "ks_stat": ks_stat,
        "ks_pvalue": ks_pvalue,
        "psi_drifted": psi_drifted,
        "ks_drifted": ks_drifted,
        "ref_count": int(len(ref)),
        "cur_count": int(len(cur)),
        "reason": "drift_threshold_exceeded" if drift_detected else "distribution_stable",
    }


# Псевдонимы для совместимости с тестами и внешними вызывающими модулями
evaluate_model_drift = evaluate_price_drift
compute_psi_and_ks = evaluate_price_drift


def task_check_model_drift(city: str = "moscow", **kwargs: Any) -> bool:
    """
    ShortCircuitOperator callable: сравнивает распределение price_per_m2
    против сохранённого эталона (или временного разбиения по first_seen_at/parsed_at).
    Возвращает True (переобучать), если зафиксирован дрейф или force_retrain=True.
    """
    city_key = city.strip().lower()
    runtime_params = _extract_runtime_params(kwargs)
    if not _is_city_enabled(city_key, runtime_params):
        logger.info("[%s] Город исключен из cities=%s — пропуск переобучения.", city_key, runtime_params["cities"])
        return False

    force_retrain = bool(runtime_params.get("force_retrain", False))
    psi_threshold = float(runtime_params.get("psi_threshold", 0.2))
    ks_alpha = float(runtime_params.get("ks_alpha", 0.05))

    model_path = PROJECT_ROOT / "ml_service" / "models" / f"catboost_spatial_{city_key}.cbm"
    if not model_path.exists():
        logger.warning("[%s] Модель %s отсутствует — требуется обучение.", city_key, model_path)
        return True

    enriched_csv = PROJECT_ROOT / "data" / "processed" / city_key / "enriched_listings.csv"
    if not enriched_csv.exists():
        logger.warning("[%s] Обогащенный датасет %s не найден.", city_key, enriched_csv)
        return force_retrain

    usecols = ["price_per_m2", "first_seen_at", "parsed_at"]
    df_head = pd.read_csv(enriched_csv, nrows=5, low_memory=False)
    present_cols = [c for c in usecols if c in df_head.columns]
    if "price_per_m2" not in present_cols:
        logger.warning("[%s] В %s отсутствует колонка price_per_m2.", city_key, enriched_csv)
        return force_retrain

    df = pd.read_csv(enriched_csv, usecols=present_cols, low_memory=False)
    df["price_per_m2"] = pd.to_numeric(df["price_per_m2"], errors="coerce")
    df = df[df["price_per_m2"].notna() & (df["price_per_m2"] > 0)].copy()

    baseline_path = PROJECT_ROOT / "ml_service" / "models" / f"drift_baseline_{city_key}.npy"
    cur_values = df["price_per_m2"].to_numpy(dtype=float)

    if baseline_path.exists():
        ref_values = np.load(baseline_path)
        split_mode = "saved_baseline"
    else:
        ts_col = "first_seen_at" if "first_seen_at" in df.columns else ("parsed_at" if "parsed_at" in df.columns else None)
        if ts_col is not None:
            df["_ts"] = pd.to_datetime(df[ts_col], utc=True, errors="coerce")
            df = df.sort_values("_ts", na_position="first")
        mid = len(df) // 2
        ref_values = df["price_per_m2"].iloc[:mid].to_numpy(dtype=float)
        cur_values = df["price_per_m2"].iloc[mid:].to_numpy(dtype=float)
        split_mode = "temporal_split"

    drift_res = evaluate_price_drift(
        ref_values,
        cur_values,
        psi_threshold=psi_threshold,
        ks_alpha=ks_alpha,
    )
    logger.info(
        "[%s] Drift check (%s): PSI=%.4f (thr=%.2f), KS_stat=%.4f, KS_p=%.4g (alpha=%.3f), "
        "drift_detected=%s, force_retrain=%s",
        city_key,
        split_mode,
        drift_res["psi"],
        psi_threshold,
        drift_res["ks_stat"],
        drift_res["ks_pvalue"],
        ks_alpha,
        drift_res["drift_detected"],
        force_retrain,
    )

    if force_retrain:
        return True
    return bool(drift_res["drift_detected"])


# =====================================================================
# 5. Горячая перезагрузка ML API
# =====================================================================
def task_reload_ml_api(url: str = ML_SERVICE_RELOAD_URL, timeout: float = 180.0, **kwargs: Any) -> Dict[str, Any]:
    """Отправляет POST-запрос на перезагрузку моделей/слоёв ML API и проверяет HTTP 200."""
    import json as _json

    req = urllib.request.Request(url, data=b"", method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status_code = resp.status
            body = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace") if exc.fp else ""
        raise RuntimeError(f"ML API reload failed with HTTP {exc.code}: {err_body}") from exc

    if status_code != 200:
        raise RuntimeError(f"ML API reload expected HTTP 200, got {status_code}: {body}")

    payload = _json.loads(body) if body.strip() else {}
    logger.info("ML API reload succeeded (HTTP %d): %s", status_code, payload)
    return {"status_code": status_code, "response": payload}


# =====================================================================
# 6. Определение графа DAG (Airflow 2.10+ стандарт)
# =====================================================================
DEFAULT_ARGS = {
    "owner": "arseniy.perfilov",
    "depends_on_past": False,
    "email_on_failure": False,
    "email_on_retry": False,
    "retries": 1,
    "retry_delay": timedelta(minutes=3),
    "start_date": datetime(2026, 1, 1),
}

DAG_PARAMS = {
    "crawl_enabled": Param(
        True,
        type="boolean",
        description="Включить автоматический headless-сбор объявлений с Яндекс.Недвижимости",
    ),
    "cities": Param(
        ["moscow", "spb", "saratov"],
        type="array",
        description="Список городов для выполнения пайплайна",
    ),
    "crawl_max_pages": Param(
        2,
        type="integer",
        minimum=1,
        maximum=50,
        description="Максимум страниц на сегмент при сборе ссылок",
    ),
    "crawl_limit": Param(
        50,
        type="integer",
        minimum=1,
        maximum=5000,
        description="Лимит карточек на город при сборе деталей",
    ),
    "actuality_batch_size": Param(
        25,
        type="integer",
        minimum=0,
        maximum=500,
        description="Размер батча приоритетной проверки актуальности лотов",
    ),
    "force_retrain": Param(
        False,
        type="boolean",
        description="Принудительно переобучить CatBoost+LightGBM модели даже при отсутствии дрейфа",
    ),
    "psi_threshold": Param(
        0.2,
        type="number",
        minimum=0.0,
        description="Порог PSI (Population Stability Index) для запуска переобучения",
    ),
    "ks_alpha": Param(
        0.05,
        type="number",
        minimum=0.0,
        maximum=1.0,
        description="Уровень значимости альфа критерия Колмогорова–Смирнова",
    ),
}

with DAG(
    dag_id="real_estate_spatial_etl_ml_pipeline",
    default_args=DEFAULT_ARGS,
    description=(
        "Мультигородской ETL/ML-конвейер (Москва, СПб, Саратов): headless-сбор Яндекс, "
        "трекинг актуальности/истории цен, аудит AuditInspector, H3+OSM обогащение, "
        "ClickHouse OLAP, детекция дрейфа (PSI + KS) и переобучение CatBoost."
    ),
    start_date=datetime(2026, 1, 1),
    schedule="0 3 * * *",
    catchup=False,
    max_active_runs=1,
    params=DAG_PARAMS,
    tags=["real_estate", "spatial_ml", "clickhouse", "catboost", "h3", "lifecycle"],
) as dag:

    task_reload_api = PythonOperator(
        task_id="reload_ml_api",
        python_callable=task_reload_ml_api,
        op_kwargs={"url": ML_SERVICE_RELOAD_URL},
        trigger_rule="none_failed_min_one_success",
    )

    for city in TARGET_CITIES:
        with TaskGroup(group_id=city, tooltip=f"ETL + ML pipeline for {city}") as city_group:
            crawl_cmd = (
                "cd \"${GEOESTATE_PROJECT_ROOT:-$(pwd)}\" && "
                "{% set p = dag_run.conf if dag_run and dag_run.conf else {} %}"
                "{% set enabled = p.get('crawl_enabled', params.crawl_enabled) %}"
                "{% set cities_list = p.get('cities', params.cities) %}"
                "{% set max_pages = p.get('crawl_max_pages', params.crawl_max_pages) %}"
                "{% set limit = p.get('crawl_limit', params.crawl_limit) %}"
                f"{{% if enabled and ('{city}' in cities_list) %}}"
                f"if python3 -c \"import sys; from pipeline.airflow.dags.real_estate_etl_ml_dag import _has_active_host_collector; sys.exit(0 if _has_active_host_collector('{city}') else 1)\"; then "
                f"echo \"[{city}] Пропуск краулинга: обнаружен активный хостовый коллектор (.collector.lock)\"; "
                "else "
                f"python3 -m parser.links_collector --city {city} --headless --max-pages {{{{ max_pages }}}} --target {{{{ limit }}}} && "
                f"python3 -m parser.details_collector --city {city} --source yandex --headless --skip-if-locked --limit {{{{ limit }}}}; "
                "fi"
                "{% else %}"
                f"echo \"[{city}] Пропуск краулинга Яндекса (crawl_enabled={{{{ enabled }}}}, cities={{{{ cities_list }}}})\""
                "{% endif %}"
            )
            crawl_task = BashOperator(
                task_id="crawl_yandex_listings",
                bash_command=crawl_cmd,
            )

            actuality_task = PythonOperator(
                task_id="check_actuality_and_lifecycle",
                python_callable=task_check_actuality,
                op_kwargs={"city": city},
            )

            validate_task = PythonOperator(
                task_id="validate_raw_data",
                python_callable=task_validate_raw_data,
                op_kwargs={"city": city},
            )

            enrich_task = PythonOperator(
                task_id="enrich_features_h3_osm",
                python_callable=task_enrich_features,
                op_kwargs={"city": city},
            )

            clickhouse_cmd = (
                "cd \"${GEOESTATE_PROJECT_ROOT:-$(pwd)}\" && "
                "{% set p = dag_run.conf if dag_run and dag_run.conf else {} %}"
                "{% set cities_list = p.get('cities', params.cities) %}"
                f"{{% if '{city}' in cities_list %}}"
                f"python3 -m storage.clickhouse.loader --city {city} --host clickhouse --port 8123"
                "{% else %}"
                f"echo \"[{city}] Пропуск загрузки в ClickHouse (город исключён из cities)\""
                "{% endif %}"
            )
            clickhouse_task = BashOperator(
                task_id="load_to_clickhouse_olap",
                bash_command=clickhouse_cmd,
            )

            drift_task = ShortCircuitOperator(
                task_id="check_model_drift",
                python_callable=task_check_model_drift,
                op_kwargs={"city": city},
                ignore_downstream_trigger_rules=False,
            )

            retrain_cmd = (
                "cd \"${GEOESTATE_PROJECT_ROOT:-$(pwd)}\" && "
                f"python3 -m ml_service.trainer --city {city}"
            )
            retrain_task = BashOperator(
                task_id="retrain_catboost_model",
                bash_command=retrain_cmd,
            )

            crawl_task >> actuality_task >> validate_task >> enrich_task >> clickhouse_task
            clickhouse_task >> drift_task >> retrain_task
            clickhouse_task >> task_reload_api
            retrain_task >> task_reload_api
