"""Shared opaque-box helpers, fixtures, and environment adapters for E2E Tiers 1–4."""

from __future__ import annotations

import base64
import contextlib
import importlib.util
import json
import os
import sys
import types
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

DATA_RAW_DIR = PROJECT_ROOT / "data" / "raw"
DATA_PROCESSED_DIR = PROJECT_ROOT / "data" / "processed"
DATA_GEO_OSM_DIR = PROJECT_ROOT / "data" / "geo_osm"
DAG_FILE = PROJECT_ROOT / "pipeline" / "airflow" / "dags" / "real_estate_etl_ml_dag.py"
DOCKER_COMPOSE_FILE = PROJECT_ROOT / "docker-compose.yml"
AIRFLOW_DOCKERFILE = PROJECT_ROOT / "pipeline" / "airflow" / "Dockerfile"
WEB_DIR = PROJECT_ROOT / "web"

TARGET_CITIES = ("moscow", "spb", "saratov")

CITY_SAMPLE_COORDS: Dict[str, Tuple[float, float]] = {
    "moscow": (55.751244, 37.618423),
    "spb": (59.934280, 30.335099),
    "saratov": (51.533562, 46.034266),
}


def is_live_docker_enabled() -> bool:
    """True when --live-docker or E2E_LIVE_DOCKER=1 is set."""
    return os.environ.get("E2E_LIVE_DOCKER", "").strip().lower() in {"1", "true", "yes"}


def get_airflow_basic_auth() -> Tuple[str, str]:
    """Return Airflow REST API Basic Auth credentials (env-configurable, default admin:admin)."""
    user = (
        os.environ.get("AIRFLOW_API_USER")
        or os.environ.get("_AIRFLOW_WWW_USER_USERNAME")
        or os.environ.get("AIRFLOW_ADMIN_USER")
        or "admin"
    )
    password = (
        os.environ.get("AIRFLOW_API_PASSWORD")
        or os.environ.get("_AIRFLOW_WWW_USER_PASSWORD")
        or os.environ.get("AIRFLOW_ADMIN_PASSWORD")
        or "admin"
    )
    return user, password


def _build_basic_auth_header(auth: Optional[Tuple[str, str]]) -> Dict[str, str]:
    if auth is None:
        return {}
    token = base64.b64encode(f"{auth[0]}:{auth[1]}".encode("utf-8")).decode("ascii")
    return {"Authorization": f"Basic {token}"}


def probe_http_endpoint(
    url: str,
    timeout: float = 2.0,
    auth: Optional[Tuple[str, str]] = None,
) -> Tuple[bool, int, str]:
    """Perform a lightweight GET request and return (ok, status_code, body_snippet)."""
    headers = _build_basic_auth_header(auth)
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read(2048).decode("utf-8", errors="replace")
            return (200 <= resp.status < 400, resp.status, body)
    except urllib.error.HTTPError as exc:
        body = exc.read(1024).decode("utf-8", errors="replace") if exc.fp else ""
        return (False, exc.code, body)
    except Exception as exc:
        return (False, 0, str(exc))


def http_json(
    url: str,
    method: str = "GET",
    payload: Optional[Dict[str, Any]] = None,
    timeout: float = 10.0,
    auth: Optional[Tuple[str, str]] = None,
) -> Tuple[int, Any]:
    """Send an HTTP JSON request to a live service and return (status_code, decoded_json_or_text)."""
    data = None
    headers = {"Accept": "application/json"}
    headers.update(_build_basic_auth_header(auth))
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            try:
                return resp.status, json.loads(raw)
            except json.JSONDecodeError:
                return resp.status, raw
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace") if exc.fp else ""
        try:
            return exc.code, json.loads(raw)
        except json.JSONDecodeError:
            return exc.code, raw


class _LiveDockerClientAdapter:
    """Thin httpx-backed adapter matching FastAPI TestClient's HTTP interface against localhost:8000."""

    def __init__(self, base_url: str = "http://localhost:8000"):
        self.base_url = base_url.rstrip("/")

    def get(
        self,
        path: str,
        params: Any = None,
        headers: Optional[Dict[str, str]] = None,
        **kwargs: Any,
    ):
        return self._request("GET", path, params=params, headers=headers, **kwargs)

    def options(
        self,
        path: str,
        params: Any = None,
        headers: Optional[Dict[str, str]] = None,
        **kwargs: Any,
    ):
        return self._request("OPTIONS", path, params=params, headers=headers, **kwargs)

    def head(
        self,
        path: str,
        params: Any = None,
        headers: Optional[Dict[str, str]] = None,
        **kwargs: Any,
    ):
        return self._request("HEAD", path, params=params, headers=headers, **kwargs)

    def post(
        self,
        path: str,
        json: Any = None,
        params: Any = None,
        headers: Optional[Dict[str, str]] = None,
        **kwargs: Any,
    ):
        return self._request("POST", path, json_body=json, params=params, headers=headers, **kwargs)

    def put(
        self,
        path: str,
        json: Any = None,
        params: Any = None,
        headers: Optional[Dict[str, str]] = None,
        **kwargs: Any,
    ):
        return self._request("PUT", path, json_body=json, params=params, headers=headers, **kwargs)

    def patch(
        self,
        path: str,
        json: Any = None,
        params: Any = None,
        headers: Optional[Dict[str, str]] = None,
        **kwargs: Any,
    ):
        return self._request("PATCH", path, json_body=json, params=params, headers=headers, **kwargs)

    def delete(
        self,
        path: str,
        params: Any = None,
        headers: Optional[Dict[str, str]] = None,
        **kwargs: Any,
    ):
        return self._request("DELETE", path, params=params, headers=headers, **kwargs)

    def request(self, method: str, path: str, **kwargs: Any):
        json_body = kwargs.pop("json", None)
        return self._request(method, path, json_body=json_body, **kwargs)

    def _request(
        self,
        method: str,
        path: str,
        json_body: Any = None,
        headers: Optional[Dict[str, str]] = None,
        params: Any = None,
        timeout: float = 20.0,
        **kwargs: Any,
    ):
        import httpx

        if path.startswith(("http://", "https://")):
            url = path
        else:
            normalized = path if path.startswith("/") else f"/{path}"
            url = f"{self.base_url}{normalized}"

        request_kwargs: Dict[str, Any] = dict(kwargs)
        if json_body is not None and "json" not in request_kwargs:
            request_kwargs["json"] = json_body
        if headers is not None:
            request_kwargs["headers"] = headers
        if params is not None:
            request_kwargs["params"] = params

        with httpx.Client(timeout=timeout) as client:
            return client.request(method.upper(), url, **request_kwargs)


@contextlib.contextmanager
def open_api_client():
    """Yield either a live Docker HTTP client (localhost:8000) or an in-process FastAPI TestClient."""
    if is_live_docker_enabled():
        yield _LiveDockerClientAdapter("http://localhost:8000")
        return

    from fastapi.testclient import TestClient
    from ml_service.api.main import app

    with TestClient(app) as client:
        yield client


def make_apartment_payload(city: str = "moscow", **overrides: Any) -> Dict[str, Any]:
    """Build a valid ApartmentFeatureInput payload for any of the 3 target cities."""
    lat, lon = CITY_SAMPLE_COORDS.get(city, CITY_SAMPLE_COORDS["moscow"])
    base: Dict[str, Any] = {
        "city": city,
        "rooms": 2,
        "area_total": 58.0,
        "area_living": 34.0,
        "area_kitchen": 11.0,
        "latitude": lat,
        "longitude": lon,
        "floor": 6,
        "floors_total": 14,
        "building_year": 2018,
        "ceiling_height": 2.8,
        "renovation": "euro",
        "building_type": "monolith",
        "bathroom_type": "separate",
        "windows": "courtyard",
        "has_furniture": True,
        "has_appliances": True,
        "has_passenger_elevator": True,
        "has_freight_elevator": True,
        "parking_underground": False,
        "deal_direct": True,
        "description": "Светлая квартира с панорамными окнами, гардеробной и видом на парк, один собственник.",
    }
    base.update(overrides)
    return base


def make_synthetic_poi_dir(root_dir: Path, city: str = "moscow") -> Path:
    """Create minimal valid OSM POI CSV caches in a temporary directory."""
    import pandas as pd

    poi_dir = root_dir / "geo_osm"
    poi_dir.mkdir(parents=True, exist_ok=True)
    lat, lon = CITY_SAMPLE_COORDS.get(city, CITY_SAMPLE_COORDS["moscow"])

    categories = ["schools", "parks", "malls", "healthcare"]
    if city != "saratov":
        categories.append("metro")

    for idx, cat in enumerate(categories):
        df = pd.DataFrame(
            [
                {"name": f"{cat}_1", "lat": lat + 0.002 * (idx + 1), "lon": lon + 0.002},
                {"name": f"{cat}_2", "lat": lat - 0.003 * (idx + 1), "lon": lon - 0.002},
            ]
        )
        df.to_csv(poi_dir / f"{city}_{cat}.csv", index=False)
    return poi_dir


def make_synthetic_jsonl(
    path: Path,
    city: str = "moscow",
    n_active: int = 8,
    n_closed: int = 4,
    include_duplicates: bool = False,
) -> Path:
    """Write a synthetic raw details.jsonl file with lifecycle fields for opaque-box testing."""
    lat, lon = CITY_SAMPLE_COORDS.get(city, CITY_SAMPLE_COORDS["moscow"])
    rows: List[Dict[str, Any]] = []
    total = n_active + n_closed
    for i in range(total):
        closed = i >= n_active
        price = 4_500_000.0 + i * 350_000.0 if city == "saratov" else 11_000_000.0 + i * 750_000.0
        area = 42.0 + (i % 4) * 12.0
        first_seen = "2026-10-01T10:00:00+00:00"
        last_checked = "2026-10-16T10:00:00+00:00"
        closed_at = "2026-10-16T10:00:00+00:00" if closed else None
        row = {
            "offer_id": str(100000 + i),
            "url": f"https://realty.yandex.ru/offer/{100000 + i}/",
            "source": "yandex",
            "city": city,
            "title": f"{1 + (i % 3)}-к. квартира, {area} м²",
            "address": f"{city.title()}, ул. Тестовая, {i + 1}",
            "price": price,
            "price_old": price + 500_000.0 if i % 3 == 0 else None,
            "price_change_pct": round(((price - (price + 500_000.0)) / (price + 500_000.0)) * 100, 2) if i % 3 == 0 else None,
            "price_per_m2": round(price / area, 2),
            "rooms": 1 + (i % 3),
            "area_total": area,
            "area_living": round(area * 0.6, 1),
            "area_kitchen": 10.0,
            "floor": 2 + (i % 8),
            "floors_total": 12,
            "building_year": 2015 + (i % 5),
            "renovation": "евроремонт" if i % 2 == 0 else "косметический",
            "building_type": "монолитный",
            "bathroom_type": "раздельный",
            "windows_view": "во двор",
            "latitude": lat + (i - total / 2) * 0.004,
            "longitude": lon + (i - total / 2) * 0.004,
            "description": "Панорамные окна, гардеробная, тихий двор, свободная продажа.",
            "is_closed": closed,
            "parsed_at": first_seen,
            "first_seen_at": first_seen,
            "last_checked_at": last_checked,
            "closed_at": closed_at,
            "days_on_market": 15,
            "has_passenger_elevator": True,
            "has_freight_elevator": i % 2 == 0,
            "parking_type": "подземная" if i % 2 == 0 else "открытая во дворе",
            "yard_type": "закрытый двор",
            "deal_type": "прямая продажа",
            "sale_method": "свободная продажа",
        }
        rows.append(row)
        if include_duplicates and i == 0:
            rows.append(dict(row))

    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
    return path


def load_dag_module_with_optional_stubs() -> Tuple[types.ModuleType, Dict[str, Any]]:
    """
    Import pipeline/airflow/dags/real_estate_etl_ml_dag.py in an isolated module object.
    If Apache Airflow is not installed in the local Python venv, install lightweight
    Airflow module shims temporarily in sys.modules ONLY for the duration of module loading,
    capturing created DAG, TaskGroup, and Operators for structural inspection.
    """
    captured: Dict[str, Any] = {"dags": [], "tasks": [], "task_groups": [], "edges": []}

    airflow_installed = importlib.util.find_spec("airflow") is not None
    saved_modules: Dict[str, Any] = {}

    if not airflow_installed:
        class _StubDAG:
            _stack: List[Any] = []

            def __init__(self, *args, **kwargs):
                self.dag_id = kwargs.get("dag_id", args[0] if args else "dag")
                self.default_args = kwargs.get("default_args", {})
                self.schedule = kwargs.get("schedule", kwargs.get("schedule_interval"))
                self.schedule_interval = kwargs.get("schedule_interval", self.schedule)
                self.start_date = kwargs.get("start_date", self.default_args.get("start_date"))
                self.catchup = kwargs.get("catchup")
                self.params = kwargs.get("params", {})
                self.tags = kwargs.get("tags", [])
                self.tasks: List[Any] = []
                self.task_dict: Dict[str, Any] = {}
                captured["dags"].append(self)

            def __enter__(self):
                _StubDAG._stack.append(self)
                return self

            def __exit__(self, *exc):
                if _StubDAG._stack and _StubDAG._stack[-1] is self:
                    _StubDAG._stack.pop()

        class _StubTaskGroup:
            _stack: List[Any] = []

            def __init__(self, group_id: str, **kwargs):
                self.group_id = group_id
                self.kwargs = kwargs
                self.children: List[Any] = []
                captured["task_groups"].append(self)

            def __enter__(self):
                _StubTaskGroup._stack.append(self)
                return self

            def __exit__(self, *exc):
                if _StubTaskGroup._stack and _StubTaskGroup._stack[-1] is self:
                    _StubTaskGroup._stack.pop()

            def __rshift__(self, other):
                captured["edges"].append((self.group_id, getattr(other, "task_id", getattr(other, "group_id", str(other)))))
                return other

        class _StubOperator:
            _operator_name: Optional[str] = None

            def __init__(self, task_id: str, **kwargs):
                self.raw_task_id = task_id
                prefix = ".".join(g.group_id for g in _StubTaskGroup._stack)
                self.task_id = f"{prefix}.{task_id}" if prefix else task_id
                self.operator_type = self._operator_name or self.__class__.__name__
                self.kwargs = kwargs
                for key, val in kwargs.items():
                    setattr(self, key, val)
                if _StubDAG._stack:
                    dag = _StubDAG._stack[-1]
                    dag.tasks.append(self)
                    dag.task_dict[self.task_id] = self
                if _StubTaskGroup._stack:
                    _StubTaskGroup._stack[-1].children.append(self)
                captured["tasks"].append(self)

            def __rshift__(self, other):
                targets = other if isinstance(other, (list, tuple)) else [other]
                for tgt in targets:
                    captured["edges"].append((self.task_id, getattr(tgt, "task_id", getattr(tgt, "group_id", str(tgt)))))
                return other

            def __rrshift__(self, other):
                sources = other if isinstance(other, (list, tuple)) else [other]
                for src in sources:
                    captured["edges"].append((getattr(src, "task_id", getattr(src, "group_id", str(src))), self.task_id))
                return self

        class _StubParam:
            def __init__(self, default=None, **kwargs):
                self.default = default
                self.kwargs = kwargs

        class BashOperator(_StubOperator):
            _operator_name = "BashOperator"

        class PythonOperator(_StubOperator):
            _operator_name = "PythonOperator"

        class ShortCircuitOperator(_StubOperator):
            _operator_name = "ShortCircuitOperator"

        class EmptyOperator(_StubOperator):
            _operator_name = "EmptyOperator"

        stub_mods = {
            "airflow": types.ModuleType("airflow"),
            "airflow.operators": types.ModuleType("airflow.operators"),
            "airflow.operators.bash": types.ModuleType("airflow.operators.bash"),
            "airflow.operators.python": types.ModuleType("airflow.operators.python"),
            "airflow.operators.empty": types.ModuleType("airflow.operators.empty"),
            "airflow.utils": types.ModuleType("airflow.utils"),
            "airflow.utils.task_group": types.ModuleType("airflow.utils.task_group"),
            "airflow.utils.dates": types.ModuleType("airflow.utils.dates"),
            "airflow.models": types.ModuleType("airflow.models"),
            "airflow.models.param": types.ModuleType("airflow.models.param"),
        }
        stub_mods["airflow"].DAG = _StubDAG
        stub_mods["airflow.operators.bash"].BashOperator = BashOperator
        stub_mods["airflow.operators.python"].PythonOperator = PythonOperator
        stub_mods["airflow.operators.python"].ShortCircuitOperator = ShortCircuitOperator
        stub_mods["airflow.operators.empty"].EmptyOperator = EmptyOperator
        stub_mods["airflow.utils.task_group"].TaskGroup = _StubTaskGroup
        stub_mods["airflow.utils.dates"].days_ago = lambda n: datetime.now(timezone.utc)
        stub_mods["airflow.models.param"].Param = _StubParam

        for name, mod in stub_mods.items():
            saved_modules[name] = sys.modules.get(name)
            sys.modules[name] = mod

    try:
        spec = importlib.util.spec_from_file_location("e2e_loaded_dag", str(DAG_FILE))
        if spec is None or spec.loader is None:
            raise RuntimeError(f"Cannot load DAG spec from {DAG_FILE}")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module, captured
    finally:
        if not airflow_installed:
            for name, prev in saved_modules.items():
                if prev is None:
                    sys.modules.pop(name, None)
                else:
                    sys.modules[name] = prev
