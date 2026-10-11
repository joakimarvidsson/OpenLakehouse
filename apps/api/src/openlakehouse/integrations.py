"""Reachability of the optional full-profile services (Dagster, Marquez), cached briefly.

Used by ``/api/capabilities``, ``/api/orchestration/status`` and ``/api/health``. Nothing is probed
unless the service is configured (lite profile: no network calls).
"""

from __future__ import annotations

import threading
import time
from typing import Any

import httpx

from .config import get_settings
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


def status(fresh: bool = False) -> dict[str, Any]:
    """``{"executor", "dagster": {...}, "lineage_export": {...}}`` (cached for a few seconds)."""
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
    }
    with _lock:
        _cache = (time.time(), out)
    return out
