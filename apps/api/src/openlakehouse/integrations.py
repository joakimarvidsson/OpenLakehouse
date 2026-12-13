"""Reachability of optional services (Dagster, Marquez, Trino, Spark; the notebook server; MLflow), cached briefly.

Used by ``/api/capabilities``, ``/api/orchestration/status`` and ``/api/health``. Nothing is probed
unless the service is configured (lite profile: no network calls).
"""

from __future__ import annotations

import socket
import ssl
import threading
import time
from typing import Any
from urllib.parse import urlparse

import httpx

from .config import get_settings
from .ml import mlflow_health
from .notebooks import agent_health
from .pipelines.dagster_client import DagsterClient, DagsterError

_TTL_S = 10.0
_lock = threading.Lock()
_cache: tuple[float, dict[str, Any]] | None = None


def _dagster() -> dict[str, Any]:
    s = get_settings()
    out: dict[str, Any] = {
        "configured": bool(s.dagster_url),
        "reachable": None,
        "version": None,
        "url": s.dagster_public_url or s.dagster_url,
        "error": None,
    }
    if not s.dagster_url:
        return out
    try:
        out["version"] = DagsterClient(timeout=3).version()
        out["reachable"] = True
    except DagsterError as e:
        out["reachable"], out["error"] = False, str(e)[:300]
    return out


def _marquez() -> dict[str, Any]:
    s = get_settings()
    out: dict[str, Any] = {
        "configured": bool(s.marquez_url),
        "reachable": None,
        "url": s.marquez_public_url or s.marquez_url,
        "error": None,
    }
    if not s.marquez_url:
        return out
    try:
        r = httpx.get(f"{s.marquez_url.rstrip('/')}/api/v1/namespaces", timeout=3)
        out["reachable"] = r.status_code == 200
        if r.status_code != 200:
            out["error"] = f"HTTP {r.status_code}"
    except httpx.HTTPError as e:
        out["reachable"], out["error"] = False, f"{type(e).__name__}: {e}"[:300]
    return out


def _trino() -> dict[str, Any]:
    """``GET /v1/info`` needs no credentials; a coordinator that is still starting is not reachable."""
    s = get_settings()
    out: dict[str, Any] = {"configured": bool(s.trino_url), "reachable": None, "version": None, "error": None}
    if not s.trino_url:
        return out
    if not (s.trino_ro_password and s.trino_rw_password):
        out["reachable"], out["error"] = False, "OLH_TRINO_RO_PASSWORD / OLH_TRINO_RW_PASSWORD are not set"
        return out
    from .lakehouse.engines import trino_cert_path

    cert = trino_cert_path(s)
    verify: ssl.SSLContext | bool = (
        ssl.create_default_context(cafile=str(cert)) if s.trino_url.startswith("https") and cert.exists() else True
    )
    try:
        r = httpx.get(f"{s.trino_url.rstrip('/')}/v1/info", timeout=3, verify=verify)
        info = r.json() if r.status_code == 200 else {}
        out["version"] = (info.get("nodeVersion") or {}).get("version")
        out["reachable"] = r.status_code == 200 and info.get("starting") is False
        if not out["reachable"]:
            out["error"] = "starting" if info.get("starting") else f"HTTP {r.status_code}"
    except (httpx.HTTPError, ValueError) as e:
        out["reachable"], out["error"] = False, f"{type(e).__name__}: {e}"[:300]
    return out


def _spark() -> dict[str, Any]:
    """TCP reachability of the Spark Connect endpoint (``sc://host:port``)."""
    s = get_settings()
    out: dict[str, Any] = {"configured": bool(s.spark_connect_url), "reachable": None, "error": None}
    if not s.spark_connect_url:
        return out
    u = urlparse(s.spark_connect_url)
    try:
        with socket.create_connection((u.hostname or "spark", u.port or 15002), timeout=3):
            out["reachable"] = True
    except OSError as e:
        out["reachable"], out["error"] = False, f"{type(e).__name__}: {e}"[:300]
    return out


def status(fresh: bool = False) -> dict[str, Any]:
    """``{"executor", "dagster", "lineage_export", "trino", "spark"}`` (cached for a few seconds)."""
    global _cache
    with _lock:
        if not fresh and _cache and time.time() - _cache[0] < _TTL_S:
            return _cache[1]
    s = get_settings()
    out = {
        "executor": s.executor,
        "dagster": _dagster(),
        "lineage_export": {
            "configured": bool(s.openlineage_url),
            "endpoint": s.openlineage_url,
            "marquez": _marquez(),
        },
        "trino": _trino(),
        "spark": _spark(),
        "notebooks": agent_health(),
        "mlflow": mlflow_health(),
    }
    with _lock:
        _cache = (time.time(), out)
    return out
