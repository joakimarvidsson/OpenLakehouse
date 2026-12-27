"""Health, overview, compute and capability reporting."""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Annotated, Any

import httpx
import psutil
from fastapi import APIRouter, Depends
from sqlalchemy import desc, select, text
from sqlalchemy.orm import Session, selectinload

from .. import ask_model, integrations
from ..capabilities import capabilities_with_runtime
from ..config import get_settings
from ..db import PipelineRun, QueryHistory, get_db, get_engine
from ..lakehouse.catalog import get_catalog, layer_of, principal_catalog, remember_columns, table_detail
from ..lakehouse.restricted import visible_tables
from ..pipelines.runner import runner
from ..schemas import history_out, run_out
from ..security import Viewer
from .pipelines import failing_pipelines

router = APIRouter(tags=["platform"])


@router.get("/health/live")
def live() -> dict[str, str]:
    return {"status": "ok"}


def _probe(name: str, fn) -> dict[str, Any]:
    t0 = time.perf_counter()
    try:
        detail = fn()
        status = "up"
    except Exception as e:  # noqa: BLE001 — health reports any failure
        detail, status = str(e)[:300], "down"
    return {"name": name, "status": status, "detail": detail, "latency_ms": int((time.perf_counter() - t0) * 1000)}


def _reachable(info: dict[str, Any]) -> str:
    if not info["reachable"]:
        raise RuntimeError(info["error"] or "unreachable")
    return f"version {info['version']}" if info.get("version") else "reachable"


def service_health() -> list[dict[str, Any]]:
    s = get_settings()

    def pg() -> str:
        with get_engine().connect() as c:
            return str(c.execute(text("select version()")).scalar()).split(",")[0]

    def polaris() -> str:
        r = httpx.get(f"{s.polaris_mgmt_url}/q/health", timeout=5)
        r.raise_for_status()
        return r.json().get("status", "UP")

    def s3() -> str:
        r = httpx.get(f"{s.s3_endpoint}/health", timeout=5)
        r.raise_for_status()
        return "S3 API reachable"

    def catalog() -> str:
        get_catalog("read").list_namespaces()
        return f"catalog '{s.catalog}' readable"

    out = [
        _probe("postgres", pg),
        _probe("polaris", polaris),
        _probe("object-storage", s3),
        _probe("lakehouse-catalog", catalog),
    ]
    # Full-profile services are only probed when configured.
    st = integrations.status()
    for name, info in (
        ("dagster", st["dagster"]),
        ("marquez", st["lineage_export"]["marquez"]),
        ("trino", st["trino"]),
        ("spark", st["spark"]),
        ("notebooks", st["notebooks"]),
        ("mlflow", st["mlflow"]),
    ):
        if info["configured"]:
            out.append(_probe(name, lambda info=info: _reachable(info)))
    return out


@router.get("/health")
def health(p: Viewer) -> dict[str, Any]:
    services = service_health()
    return {"status": "ok" if all(x["status"] == "up" for x in services) else "degraded", "services": services}


def _gpus() -> tuple[list[dict[str, Any]], str]:
    if not shutil.which("nvidia-smi"):
        return [], "No NVIDIA driver/nvidia-smi visible to the API container; GPU workloads run on CPU."
    try:
        out = subprocess.run(  # noqa: S603,S607 — fixed argv, no shell; resolved via PATH above
            [
                "nvidia-smi",
                "--query-gpu=index,name,memory.total,memory.used,utilization.gpu",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=5,
            check=True,
        ).stdout
    except (subprocess.SubprocessError, OSError) as e:
        return [], f"nvidia-smi failed: {e}"
    gpus = []
    for line in out.strip().splitlines():
        i, name, total, used, util = [x.strip() for x in line.split(",")]
        gpus.append(
            {
                "index": int(i),
                "name": name,
                "memory_total": int(total) * 2**20,
                "memory_used": int(used) * 2**20,
                "utilization": float(util),
            }
        )
    return gpus, f"{len(gpus)} GPU(s) detected"


def compute_info() -> dict[str, Any]:
    s = get_settings()
    vm = psutil.virtual_memory()
    du = psutil.disk_usage(str(s.data_dir) if s.data_dir.exists() else "/")
    gpus, note = _gpus()
    q = runner().stats()
    return {
        "cpu_count": psutil.cpu_count(logical=True),
        "cpu_percent": psutil.cpu_percent(interval=0.2),
        "load_avg": list(os.getloadavg()),
        "mem_total": vm.total,
        "mem_used": vm.total - vm.available,
        "disk_total": du.total,
        "disk_used": du.used,
        "gpus": gpus,
        "gpu_note": note,
        "workers": [
            {"name": "api-local-executor", "kind": "in-process thread pool", "status": "up", "running": q["running"]}
            if s.executor == "inprocess"
            else {
                "name": "dagster",
                "kind": "Dagster run workers (code server)",
                "status": "up" if integrations.status()["dagster"]["reachable"] else "down",
                "running": q["running"],
            }
        ],
        "queue": q,
        "limits": {
            "max_concurrent_runs": s.max_concurrent_runs,
            "query_timeout_s": s.query_timeout_s,
            "max_result_rows": s.max_result_rows,
        },
    }


@router.get("/compute")
def compute(p: Viewer) -> dict[str, Any]:
    return compute_info()


@router.get("/capabilities")
def capabilities(p: Viewer) -> list[dict[str, Any]]:
    return capabilities_with_runtime()


def _freshness(cat: Any, name: tuple[str, ...]) -> dict[str, Any]:
    tbl, ns = cat.load_table(name), ".".join(name[:-1])
    remember_columns(ns, name[-1], tbl)  # the page people start on opens every table, so their first question need not
    d = table_detail(tbl)
    kept = ("last_updated", "current_snapshot_id", "total_records")
    return {"namespace": ns, "table": name[-1], "layer": layer_of(ns), **{k: d[k] for k in kept}}


@router.get("/overview")
def overview(p: Viewer, db: Annotated[Session, Depends(get_db)]) -> dict[str, Any]:
    services = service_health()
    runs = db.scalars(
        select(PipelineRun).options(selectinload(PipelineRun.steps)).order_by(desc(PipelineRun.created_at)).limit(10)
    ).all()
    queries = db.scalars(
        select(QueryHistory)
        .where(QueryHistory.username == p.username)
        .order_by(desc(QueryHistory.started_at))
        .limit(10)
    ).all()
    tables, alerts = [], []
    try:
        cat = principal_catalog(p)
        names = [t for ns in cat.list_namespaces() for t in visible_tables(cat, ".".join(ns))]
        # The catalog answers one table at a time. With a few hundred of them, asking in turn takes seconds.
        with ThreadPoolExecutor(8) as pool:
            tables = list(pool.map(lambda t: _freshness(cat, t), names))
    except Exception as e:  # noqa: BLE001 — overview degrades instead of failing
        alerts.append({"level": "error", "message": f"Catalog unavailable: {e}"[:300], "at": None})
    for svc in services:
        if svc["status"] != "up":
            alerts.append({"level": "error", "message": f"Service {svc['name']} is down: {svc['detail']}", "at": None})
    for f in failing_pipelines(p, db, days=30)[:10]:
        alerts.append(
            {
                "level": "warning",
                "message": f"Pipeline {f.pipeline} run failed: {f.error}"[:300],
                "at": f.failed_at,
                "link": f"/pipelines/runs/{f.run_id}",
            }
        )
    if all(svc["status"] == "up" for svc in services if svc["name"] == "mlflow"):
        alerts += ask_model.alerts()
    return {
        "services": services,
        "recent_runs": [run_out(r) for r in runs],
        "tables": tables,
        "recent_queries": [history_out(q) for q in queries],
        "alerts": alerts,
        "resources": compute_info(),
    }
