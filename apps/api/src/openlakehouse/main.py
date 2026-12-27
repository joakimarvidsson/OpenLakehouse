"""FastAPI application factory and startup sequence."""

from __future__ import annotations

import logging
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pyiceberg.exceptions import ForbiddenError
from sqlalchemy import select

from . import __version__
from .assistant import learn_columns
from .config import get_settings
from .db import User, session_scope
from .lakehouse import restricted
from .lakehouse.polaris import bootstrap_lakehouse
from .lakehouse.s3admin import ensure_mlflow_storage
from .migrate import upgrade
from .pipelines.runner import runner
from .pipelines.scheduler import scheduler
from .routers import (
    actions,
    admin,
    assistant,
    auth,
    backups,
    catalog,
    connections,
    dashboards,
    features,
    files,
    lineage,
    mcp,
    metric_alerts,
    metric_definitions,
    ml,
    models,
    notebooks,
    notify,
    oauth,
    orchestration,
    pipelines,
    platform,
    project_files,
    scim,
    sql,
    tokens,
)
from .routers import (
    metrics as metrics_router,
)
from .security import audit, hash_password

log = logging.getLogger("openlakehouse")


def ensure_admin() -> None:
    s = get_settings()
    with session_scope() as db:
        if db.scalar(select(User).where(User.role == "admin").limit(1)) is not None:
            return
        if s.admin_password is None:
            raise RuntimeError("No admin user exists and OLH_ADMIN_PASSWORD is not set")
        db.add(
            User(
                username=s.admin_user,
                display_name="Administrator",
                role="admin",
                password_hash=hash_password(s.admin_password.get_secret_value()),
            )
        )
        db.commit()
        log.info("created initial admin user %r", s.admin_user)


def check_settings() -> None:
    s = get_settings()
    if s.executor == "dagster" and not s.dagster_url:
        raise RuntimeError("OLH_EXECUTOR=dagster requires OLH_DAGSTER_URL (the Dagster webserver)")


def startup() -> None:
    check_settings()
    upgrade()
    ensure_admin()
    for attempt in range(1, 31):
        try:
            bootstrap_lakehouse()
            ensure_mlflow_storage()
            break
        except Exception as e:  # noqa: BLE001 — dependencies may still be starting
            if attempt == 30:
                raise
            log.warning("lakehouse bootstrap attempt %d failed: %s", attempt, e)
            time.sleep(2)
    r = runner()
    r.load()
    n = r.recover()
    if n:
        log.warning("marked %d interrupted pipeline run(s) as failed", n)
    log.info("pipeline executor: %s", r.executor)
    if get_settings().scheduler_enabled:
        scheduler().start()
    learn_columns()


@asynccontextmanager
async def lifespan(app: FastAPI):
    startup()
    yield
    scheduler().stop()


def create_app(run_startup: bool = True) -> FastAPI:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    app = FastAPI(
        title="OpenLakehouse API",
        version=__version__,
        docs_url="/api/docs",
        openapi_url="/api/openapi.json",
        lifespan=lifespan if run_startup else None,
    )
    for r in (
        platform.router,
        auth.router,
        catalog.router,
        sql.router,
        pipelines.router,
        orchestration.router,
        connections.router,
        dashboards.router,
        files.router,
        lineage.router,
        notebooks.router,
        ml.router,
        tokens.router,
        backups.router,
        admin.router,
        mcp.router,
        models.router,
        project_files.router,
        metrics_router.router,
        metric_alerts.router,
        notify.router,
        metric_definitions.router,
        assistant.router,
        features.router,
        scim.router,
        oauth.router,
        actions.router,
    ):
        app.include_router(r, prefix="/api")
    app.include_router(oauth.wellknown)  # /.well-known/oauth-* (ADR-0051) live at the origin's root

    @app.middleware("http")
    async def _metrics(request: Request, call_next):
        from . import metrics

        t0 = time.perf_counter()
        status = 500
        try:
            response = await call_next(request)
            status = response.status_code
            return response
        finally:
            route = request.scope.get("route")
            # Route templates only (bounded cardinality); unmatched paths share one label. Every router is
            # included under /api, and the matched route's template is relative to that prefix.
            tmpl = getattr(route, "path", None)
            path = "unmatched" if not tmpl else tmpl if tmpl.startswith("/.well-known/") else f"/api{tmpl}"
            metrics.observe_http(path, request.method, status, time.perf_counter() - t0)

    from . import tracing

    tracing.configure(app)

    @app.exception_handler(scim.ScimError)
    async def _scim_error(request: Request, exc: scim.ScimError) -> JSONResponse:
        return scim.scim_error_response(exc)

    @app.exception_handler(ForbiddenError)
    async def _forbidden(request: Request, exc: ForbiddenError) -> JSONResponse:
        audit("catalog", "denied", None, f"{request.method} {request.url.path}", str(exc)[:500])
        why = restricted.why_denied(request.url.path)
        return JSONResponse({"detail": why or f"Catalog denied the operation: {exc}"}, status_code=403)

    return app


app = create_app()
