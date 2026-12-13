"""OpenLineage HTTP transport (ADR-0012).

The control plane stores every OpenLineage RunEvent it produces (``openlineage_events``). When
``OLH_OPENLINEAGE_URL`` is set, the same event is also POSTed there (for example Marquez's
``/api/v1/lineage``). Export is best effort: a failure is returned to the caller to be logged on
the run, and never fails the pipeline.
"""

from __future__ import annotations

from typing import Any

import httpx

from ..config import get_settings


def emit(payload: dict[str, Any], url: str | None = None, timeout: float | None = None) -> str | None:
    """POST one event. Returns ``None`` on success, otherwise a short error description."""
    s = get_settings()
    url = url or s.openlineage_url
    if not url:
        return None
    try:
        r = httpx.post(
            url,
            json=payload,
            timeout=timeout if timeout is not None else s.openlineage_timeout_s,
            headers={"Content-Type": "application/json"},
        )
    except httpx.HTTPError as e:
        return f"{type(e).__name__}: {e}"[:500]
    if r.status_code >= 300:
        return f"HTTP {r.status_code}: {r.text[:300]}"
    return None
