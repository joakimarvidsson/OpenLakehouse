"""``GET /api/metrics`` for Prometheus (ADR-0028). See ``openlakehouse.metrics`` for the series."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.concurrency import run_in_threadpool
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy.orm import Session

from .. import metrics
from ..config import get_settings
from ..db import get_db
from ..security import _bearer, audit, current_principal

router = APIRouter(tags=["platform"])

CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"


@router.get("/metrics", include_in_schema=False)
async def get_metrics(
    request: Request,
    creds: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
    db: Annotated[Session, Depends(get_db)],
) -> Response:
    expected = get_settings().metrics_token
    if (
        creds is not None
        and expected is not None
        and metrics.token_matches(creds.credentials, expected.get_secret_value())
    ):
        return Response(await run_in_threadpool(metrics.render), media_type=CONTENT_TYPE)
    # Otherwise a normal login or API token with the admin role.
    p = current_principal(request, creds, db)
    if not p.has_role("admin"):
        audit("metrics.read", "denied", p.username, "/api/metrics", f"requires admin, has {p.role}")
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Metrics require the metrics token or the admin role")
    return Response(await run_in_threadpool(metrics.render), media_type=CONTENT_TYPE)
