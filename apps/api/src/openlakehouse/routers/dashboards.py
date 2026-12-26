"""Dashboards API (ADR-0020): CRUD, widgets, cached results, refresh with the caller's role, templates."""

from __future__ import annotations

import json
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import delete, select
from sqlalchemy.orm import Session, selectinload

from .. import dashboards as dash
from .. import metric_defs, versions
from ..dashboards import ChartSpec, DashboardError, ParamDef, Position
from ..db import Dashboard, DashboardResult, DashboardWidget, SavedQuery, get_db, utcnow
from ..lakehouse.catalog import access_for
from ..lakehouse.query import SqlRejected
from ..metric_defs import WidgetMetric
from ..pipelines.cron import Cron, CronError, validate_timezone
from ..security import Analyst, Principal, Viewer, audit

router = APIRouter(tags=["dashboards"])
DB = Annotated[Session, Depends(get_db)]

SOURCES = ("sql", "saved_query_id", "metric")
NAME = r"^[^\x00-\x1f]{1,128}$"


class WidgetIn(BaseModel):
    title: str = Field(min_length=1, max_length=128, pattern=NAME)
    saved_query_id: str | None = Field(None, max_length=32)
    sql: str | None = Field(None, min_length=1, max_length=100_000)
    metric: WidgetMetric | None = None
    engine: Literal["duckdb", "trino"] = "duckdb"
    chart: ChartSpec = Field(default_factory=ChartSpec)
    position: Position = Field(default_factory=Position)


class WidgetPatch(BaseModel):
    title: str | None = Field(None, min_length=1, max_length=128, pattern=NAME)
    saved_query_id: str | None = Field(None, max_length=32)
    sql: str | None = Field(None, min_length=1, max_length=100_000)
    metric: WidgetMetric | None = None
    engine: Literal["duckdb", "trino"] | None = None
    chart: ChartSpec | None = None
    position: Position | None = None
    # When the widget this change was based on was last updated (ADR-0062): refused if it changed since.
    expected_updated_at: str | None = Field(None, max_length=64)


class DashboardIn(BaseModel):
    name: str = Field(min_length=1, max_length=128, pattern=NAME)
    project: str | None = Field(None, max_length=128)
    description: str = Field("", max_length=4000)
    layout: dict[str, Any] = Field(default_factory=dict)
    parameters: list[ParamDef] = Field(default_factory=list, max_length=20)
    cache_ttl_s: int | None = Field(None, ge=0, le=7 * 86400)
    refresh_cron: str | None = Field(None, max_length=128)
    refresh_timezone: str = "UTC"
    widgets: list[WidgetIn] = Field(default_factory=list, max_length=50)


class DashboardPatch(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=128, pattern=NAME)
    project: str | None = Field(None, max_length=128)
    description: str | None = Field(None, max_length=4000)
    layout: dict[str, Any] | None = None
    parameters: list[ParamDef] | None = Field(None, max_length=20)
    cache_ttl_s: int | None = Field(None, ge=0, le=7 * 86400)
    refresh_cron: str | None = Field(None, max_length=128)
    refresh_timezone: str | None = None


class RefreshIn(BaseModel):
    params: dict[str, Any] = Field(default_factory=dict)
    force: bool = True
    widget_ids: list[str] | None = Field(None, max_length=50)


class TemplateIn(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=128, pattern=NAME)
    project: str | None = Field(None, max_length=128)


# ------------------------------------------------------------------ helpers


def can_edit(p: Principal, d: Dashboard) -> bool:
    """Analysts edit their own dashboards; engineers and admins edit any. Viewers never edit."""
    return p.has_role("engineer") or (p.has_role("analyst") and d.created_by == p.username)


def _get(db: Session, dashboard_id: str) -> Dashboard:
    d = db.scalar(select(Dashboard).where(Dashboard.id == dashboard_id).options(selectinload(Dashboard.widgets)))
    if d is None:
        raise HTTPException(404, "Dashboard not found")
    return d


def _editable(db: Session, dashboard_id: str, p: Principal, action: str) -> Dashboard:
    d = _get(db, dashboard_id)
    if not can_edit(p, d):
        audit(action, "denied", p.username, f"dashboard {d.id}", f"owner {d.created_by}, role {p.role}")
        raise HTTPException(403, "Only the dashboard's owner (analyst+) or an engineer can change it")
    return d


def _changed(db: Session, d: Dashboard, before: dict[str, Any], p: Principal) -> None:
    """Keep what a change replaced (ADR-0084), when it did change something."""
    if versions.dashboard_content(d) != before:
        versions.keep_dashboard(db, before, d, "update", p.username)
    d.updated_at = utcnow()


def _widget_out(w: DashboardWidget, saved: dict[str, str]) -> dict[str, Any]:
    return {
        "id": w.id,
        "title": w.title,
        "saved_query_id": w.saved_query_id,
        "saved_query_name": saved.get(w.saved_query_id or ""),
        "sql": w.sql,
        "metric": w.metric,
        "engine": w.engine,
        "chart": w.chart,
        "position": w.position,
        "updated_at": w.updated_at,
    }


def _summary(d: Dashboard, p: Principal) -> dict[str, Any]:
    return {
        "id": d.id,
        "name": d.name,
        "project": d.project,
        "description": d.description,
        "template": d.template,
        "widget_count": len(d.widgets),
        "created_by": d.created_by,
        "created_at": d.created_at,
        "updated_at": d.updated_at,
        "last_refreshed_at": d.last_refreshed_at,
        "refresh_cron": d.refresh_cron,
        "can_edit": can_edit(p, d),
    }


def _out(d: Dashboard, p: Principal, db: Session) -> dict[str, Any]:
    ids = [w.saved_query_id for w in d.widgets if w.saved_query_id]
    saved = {s.id: s.name for s in db.scalars(select(SavedQuery).where(SavedQuery.id.in_(ids)))} if ids else {}
    return {
        **_summary(d, p),
        "layout": d.layout,
        "parameters": d.parameters,
        "cache_ttl_s": d.cache_ttl_s,
        "refresh_timezone": d.refresh_timezone,
        "next_refresh_at": d.next_refresh_at,
        "last_refresh_error": d.last_refresh_error,
        "widgets": [_widget_out(w, saved) for w in d.widgets],
    }


def _param_defs(d: Dashboard) -> list[ParamDef]:
    try:
        return dash.parse_params(d.parameters)
    except (DashboardError, ValidationError) as e:
        raise HTTPException(422, str(e)) from None


def _check_widget(db: Session, body: WidgetIn, p: Principal, param_names: set[str]) -> None:
    if sum(map(bool, (body.sql, body.saved_query_id, body.metric))) != 1:
        raise HTTPException(422, "A widget needs exactly one of sql, saved_query_id or metric")
    sql = body.sql
    if body.metric:
        if body.engine != "duckdb":
            raise HTTPException(422, "Metrics run on DuckDB")
        try:
            row = metric_defs.by_name(db, body.metric.name)
            sql = metric_defs.compile_query(metric_defs.definition(row), body.metric, param_names)
        except (LookupError, metric_defs.MetricError) as e:
            raise HTTPException(422, str(e)) from None
    if body.saved_query_id:
        sq = db.get(SavedQuery, body.saved_query_id)
        if sq is None:
            raise HTTPException(422, "Unknown saved query")
        sql = sq.sql
    assert sql is not None
    try:
        dash.check_widget_sql(sql, body.engine, access_for(p), param_names)
    except SqlRejected as e:
        audit("dashboard.widget", "denied", p.username, sql[:500], str(e)[:500])
        raise HTTPException(422, f"Widget SQL rejected: {e}") from None


def _cron(expr: str | None, tz: str) -> datetime | None:
    if not expr:
        return None
    try:
        validate_timezone(tz)
        return Cron.parse(expr).next_after(utcnow(), tz)
    except (CronError, ValueError) as e:
        raise HTTPException(422, f"refresh_cron: {e}") from None


def _metric(body: WidgetIn) -> dict[str, Any] | None:
    return body.metric.model_dump(mode="json") if body.metric else None


def _add_widget(d: Dashboard, body: WidgetIn, index: int) -> DashboardWidget:
    w = DashboardWidget(
        title=body.title,
        saved_query_id=body.saved_query_id,
        sql=body.sql,
        metric=_metric(body),
        engine=body.engine,
        chart=body.chart.model_dump(),
        position=body.position.model_dump(),
        position_index=index,
    )
    d.widgets.append(w)
    return w


def _create(db: Session, body: DashboardIn, p: Principal, template: str | None = None) -> Dashboard:
    try:
        defs = dash.parse_params(body.parameters)
    except DashboardError as e:
        raise HTTPException(422, str(e)) from None
    names = {x.name for x in defs}
    for w in body.widgets:
        _check_widget(db, w, p, names)
    cron = " ".join(body.refresh_cron.split()) if body.refresh_cron else None
    d = Dashboard(
        name=body.name,
        project=body.project,
        description=body.description,
        layout=body.layout,
        parameters=[x.model_dump(mode="json") for x in defs],
        template=template,
        cache_ttl_s=body.cache_ttl_s,
        refresh_cron=cron,
        refresh_timezone=body.refresh_timezone,
        next_refresh_at=_cron(cron, body.refresh_timezone),
        created_by=p.username,
    )
    for i, w in enumerate(body.widgets):
        _add_widget(d, w, i)
    db.add(d)
    db.commit()
    audit("dashboard.create", "allowed", p.username, f"dashboard {d.id}", f"{d.name} ({len(body.widgets)} widgets)")
    return _get(db, d.id)


# ------------------------------------------------------------------ dashboards


@router.get("/dashboards")
def list_dashboards(p: Viewer, db: DB, project: str | None = None) -> list[dict[str, Any]]:
    q = select(Dashboard).options(selectinload(Dashboard.widgets)).order_by(Dashboard.name)
    if project:
        q = q.where(Dashboard.project == project)
    return [_summary(d, p) for d in db.scalars(q)]


@router.post("/dashboards", status_code=201)
def create_dashboard(body: DashboardIn, p: Analyst, db: DB) -> dict[str, Any]:
    return _out(_create(db, body, p), p, db)


@router.get("/dashboard-templates")
def list_templates(p: Viewer) -> list[dict[str, Any]]:
    return [
        {
            "name": k,
            "title": t["title"],
            "description": t["description"],
            "widgets": len(t["widgets"]),
            "pipeline": t.get("pipeline"),
            "needs": t.get("needs") or [t["pipeline"]],
        }
        for k, t in dash.TEMPLATES.items()
    ]


@router.post("/dashboard-templates/{name}", status_code=201)
def create_from_template(name: str, p: Analyst, db: DB, body: TemplateIn | None = None) -> dict[str, Any]:
    """Create a dashboard from a built-in template (on demand only; nothing is created automatically)."""
    t = dash.TEMPLATES.get(name)
    if t is None:
        raise HTTPException(404, f"Unknown dashboard template {name!r}")
    body = body or TemplateIn()
    spec = DashboardIn.model_validate(
        {
            "name": body.name or t["title"],
            "project": body.project,
            "description": t["description"],
            "parameters": t["parameters"],
            "widgets": t["widgets"],
        }
    )
    return _out(_create(db, spec, p, template=name), p, db)


@router.get("/dashboards/{dashboard_id}")
def get_dashboard(dashboard_id: str, p: Viewer, db: DB) -> dict[str, Any]:
    return _out(_get(db, dashboard_id), p, db)


@router.patch("/dashboards/{dashboard_id}")
def update_dashboard(dashboard_id: str, body: DashboardPatch, p: Analyst, db: DB) -> dict[str, Any]:
    d = _editable(db, dashboard_id, p, "dashboard.update")
    before = versions.dashboard_content(d)
    changes = body.model_dump(exclude_unset=True)
    if "parameters" in changes:
        try:
            defs = dash.parse_params(body.parameters or [])
        except DashboardError as e:
            raise HTTPException(422, str(e)) from None
        names = {x.name for x in defs}
        for w in d.widgets:  # every widget must still only use declared parameters
            try:
                sql = dash.widget_sql(w, db)
                missing = dash.referenced_params(sql, w.engine) - names
            except SqlRejected:
                continue
            if missing:
                raise HTTPException(422, f"Widget {w.title!r} uses undeclared parameters: {sorted(missing)}")
        d.parameters = [x.model_dump(mode="json") for x in defs]
    for k in ("name", "project", "description", "layout", "cache_ttl_s"):
        if k in changes:
            setattr(d, k, changes[k])
    if "refresh_cron" in changes or "refresh_timezone" in changes:
        cron = changes.get("refresh_cron", d.refresh_cron)
        cron = " ".join(cron.split()) if cron else None
        tz = changes.get("refresh_timezone") or d.refresh_timezone
        d.next_refresh_at = _cron(cron, tz)
        d.refresh_cron, d.refresh_timezone = cron, tz
    _changed(db, d, before, p)
    db.commit()
    audit("dashboard.update", "allowed", p.username, f"dashboard {d.id}", str(sorted(changes)))
    return _out(_get(db, d.id), p, db)


@router.delete("/dashboards/{dashboard_id}", status_code=204)
def delete_dashboard(dashboard_id: str, p: Analyst, db: DB) -> Response:
    d = _editable(db, dashboard_id, p, "dashboard.delete")
    name = d.name
    versions.keep_dashboard(db, versions.dashboard_content(d), d, "delete", p.username)
    db.delete(d)
    db.commit()
    audit("dashboard.delete", "allowed", p.username, f"dashboard {dashboard_id}", name)
    return Response(status_code=204)


# ------------------------------------------------------------------ earlier versions (ADR-0084)


@router.get("/dashboards/{dashboard_id}/versions")
def dashboard_versions(dashboard_id: str, p: Analyst, db: DB) -> list[dict[str, Any]]:
    """What the dashboard was before each change, the latest first. For those who may change it."""
    d = _editable(db, dashboard_id, p, "dashboard.versions")
    return versions.history(db, "dashboard", d.id, versions.dashboard_content(d))


def set_content(db: Session, d: Dashboard, c: dict[str, Any], p: Principal) -> None:
    """Check ``c`` (as ``versions.dashboard_content`` makes it) and make it the content of ``d``, without committing."""
    names = {x.name for x in dash.parse_params([ParamDef.model_validate(x) for x in c["parameters"]])}
    for w in c["widgets"]:  # a saved query can be gone by now, for example
        _check_widget(db, WidgetIn.model_validate({k: w.get(k) for k in WidgetIn.model_fields}), p, names)
    next_refresh = _cron(c["refresh_cron"], c["refresh_timezone"])
    old = {w.id: w for w in d.widgets}
    for k in versions.DASHBOARD_FIELDS:
        setattr(d, k, c[k])
    d.next_refresh_at = next_refresh
    rows = []
    for want in c["widgets"]:
        row = old.get(want["id"]) or DashboardWidget()
        fields = (*versions.WIDGET_FIELDS, "metric")
        if any(getattr(row, k) != want.get(k) for k in fields):
            for k in fields:
                setattr(row, k, want.get(k))
            row.updated_at = utcnow()
            if want["id"] in old:  # cached results of the other version
                db.execute(delete(DashboardResult).where(DashboardResult.widget_id == row.id))
        rows.append(row)
    d.widgets = rows
    db.add(d)


@router.post("/dashboards/{dashboard_id}/versions/{version_id}/restore")
def restore_dashboard(dashboard_id: str, version_id: str, p: Analyst, db: DB) -> dict[str, Any]:
    """Make an earlier version the current one; what it replaces becomes a version too. Also for a deleted dashboard."""
    v = versions.get(db, "dashboard", dashboard_id, version_id)
    d = db.scalar(select(Dashboard).where(Dashboard.id == dashboard_id).options(selectinload(Dashboard.widgets)))
    owner = d.created_by if d else (v.content["created_by"] if v else None)
    if owner is None:
        raise HTTPException(404, "Dashboard not found")
    if not (p.has_role("engineer") or owner == p.username):
        audit("dashboard.restore", "denied", p.username, f"dashboard {dashboard_id}", f"owner {owner}, role {p.role}")
        raise HTTPException(403, "Only the dashboard's owner (analyst+) or an engineer can change it")
    if v is None:
        raise HTTPException(404, "Version not found")
    c = v.content
    before = versions.dashboard_content(d) if d else None
    if before == c:
        raise HTTPException(409, "The dashboard already is this version")
    d = d or Dashboard(id=dashboard_id)
    set_content(db, d, c, p)
    if before is not None:
        versions.keep_dashboard(db, before, d, "restore", p.username)
    d.updated_at = utcnow()
    db.commit()
    audit("dashboard.restore", "allowed", p.username, f"dashboard {d.id}", f"version {version_id}")
    db.expire_all()
    return _out(_get(db, d.id), p, db)


@router.get("/deleted-dashboards")
def deleted_dashboards(p: Analyst, db: DB) -> list[dict[str, Any]]:
    """Deleted dashboards the caller may restore, with the version to restore."""
    return [
        {
            "id": v.asset,
            "name": v.content["name"],
            "version_id": v.id,
            "deleted_by": v.changed_by,
            "deleted_at": v.changed_at,
        }
        for v in versions.deleted(db, "dashboard", set(db.scalars(select(Dashboard.id))))
        if p.has_role("engineer") or v.content["created_by"] == p.username
    ]


# ------------------------------------------------------------------ widgets


@router.post("/dashboards/{dashboard_id}/widgets", status_code=201)
def add_widget(dashboard_id: str, body: WidgetIn, p: Analyst, db: DB) -> dict[str, Any]:
    d = _editable(db, dashboard_id, p, "dashboard.widget")
    if len(d.widgets) >= 50:
        raise HTTPException(422, "A dashboard has at most 50 widgets")
    _check_widget(db, body, p, {x.name for x in _param_defs(d)})
    before = versions.dashboard_content(d)
    w = _add_widget(d, body, max((x.position_index for x in d.widgets), default=-1) + 1)
    db.flush()  # gives the widget its id
    _changed(db, d, before, p)
    db.commit()
    audit("dashboard.widget.create", "allowed", p.username, f"dashboard {d.id} widget {w.id}", body.title)
    return _out(_get(db, d.id), p, db)


@router.patch("/dashboards/{dashboard_id}/widgets/{widget_id}")
def update_widget(dashboard_id: str, widget_id: str, body: WidgetPatch, p: Analyst, db: DB) -> dict[str, Any]:
    d = _editable(db, dashboard_id, p, "dashboard.widget")
    w = next((x for x in d.widgets if x.id == widget_id), None)
    if w is None:
        raise HTTPException(404, "Widget not found")
    if body.expected_updated_at is not None and body.expected_updated_at != w.updated_at.isoformat():
        raise HTTPException(409, f"Widget {w.title!r} was changed since this edit was drafted; ask for a new draft")
    changes = body.model_dump(exclude_unset=True, exclude={"expected_updated_at"})
    # A new source replaces the one it had.
    kept = {k: getattr(w, k) for k in SOURCES} if not any(changes.get(k) for k in SOURCES) else dict.fromkeys(SOURCES)
    merged = WidgetIn(
        title=changes.get("title") or w.title,
        **{**kept, **{k: changes[k] for k in SOURCES if k in changes}},
        engine=changes.get("engine") or w.engine,
        chart=body.chart if body.chart is not None else ChartSpec.model_validate(w.chart),
        position=body.position if body.position is not None else Position.model_validate(w.position),
    )
    _check_widget(db, merged, p, {x.name for x in _param_defs(d)})
    before = versions.dashboard_content(d)
    w.title, w.sql, w.saved_query_id, w.engine = merged.title, merged.sql, merged.saved_query_id, merged.engine
    w.metric = _metric(merged)
    w.chart, w.position = merged.chart.model_dump(), merged.position.model_dump()
    w.updated_at = utcnow()
    _changed(db, d, before, p)
    db.commit()
    audit("dashboard.widget.update", "allowed", p.username, f"dashboard {d.id} widget {w.id}", str(sorted(changes)))
    return _out(_get(db, d.id), p, db)


@router.delete("/dashboards/{dashboard_id}/widgets/{widget_id}", status_code=204)
def delete_widget(dashboard_id: str, widget_id: str, p: Analyst, db: DB) -> Response:
    d = _editable(db, dashboard_id, p, "dashboard.widget")
    w = next((x for x in d.widgets if x.id == widget_id), None)
    if w is None:
        raise HTTPException(404, "Widget not found")
    before = versions.dashboard_content(d)
    d.widgets.remove(w)
    _changed(db, d, before, p)
    db.commit()
    audit("dashboard.widget.delete", "allowed", p.username, f"dashboard {d.id} widget {widget_id}", None)
    return Response(status_code=204)


# ------------------------------------------------------------------ results


def _values(d: Dashboard, given: dict[str, Any]) -> dict[str, Any]:
    try:
        return dash.resolve_params(_param_defs(d), given)
    except DashboardError as e:
        raise HTTPException(422, str(e)) from None


@router.get("/dashboards/{dashboard_id}/results")
def get_results(
    dashboard_id: str, p: Viewer, db: DB, params: str | None = Query(None, max_length=8000)
) -> dict[str, Any]:
    """Cached results for the given parameter values (JSON object). Never runs SQL: viewers see what the last
    refresh computed."""
    d = _get(db, dashboard_id)
    try:
        given = json.loads(params) if params else {}
    except json.JSONDecodeError:
        raise HTTPException(422, "params must be a JSON object") from None
    if not isinstance(given, dict):
        raise HTTPException(422, "params must be a JSON object")
    values = _values(d, given)
    return {
        "dashboard_id": d.id,
        "params": {k: dash._jsonish(v) for k, v in values.items()},
        "last_refreshed_at": d.last_refreshed_at,
        "results": dash.cached_results(d, values, db, p),
    }


@router.post("/dashboards/{dashboard_id}/refresh")
async def refresh_dashboard(dashboard_id: str, p: Analyst, db: DB, body: RefreshIn | None = None) -> dict[str, Any]:
    """Run every widget (or ``widget_ids``) as the caller — with the caller's role and the SQL guard — and cache
    the results. Viewers cannot refresh (running SQL needs the analyst role); they read cached results."""
    body = body or RefreshIn()
    d = _get(db, dashboard_id)
    values = _values(d, body.params)
    results = await run_in_threadpool(dash.refresh, d.id, p, access_for(p), values, body.force, body.widget_ids)
    rejected = [k for k, v in results.items() if v["status"] == "rejected"]
    audit(
        "dashboard.refresh",
        "allowed" if not rejected else "denied",
        p.username,
        f"dashboard {d.id}",
        f"{len(results)} widgets, {len(rejected)} rejected" if rejected else f"{len(results)} widgets",
    )
    db.expire_all()
    d = _get(db, dashboard_id)
    return {
        "dashboard_id": d.id,
        "params": {k: dash._jsonish(v) for k, v in values.items()},
        "last_refreshed_at": d.last_refreshed_at,
        "results": results,
    }
