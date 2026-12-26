"""Metrics that are defined once and asked for by name (ADR-0096)."""

from __future__ import annotations

from typing import Annotated, Any

import duckdb
from fastapi import APIRouter, Depends, HTTPException, Response
from pyiceberg.exceptions import ForbiddenError, NoSuchNamespaceError, NoSuchTableError
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .. import metric_defs as md
from .. import versions
from ..config import PROD
from ..db import Dashboard, DashboardResult, DashboardWidget, MetricDef, get_db, utcnow
from ..lakehouse.query import SqlRejected
from ..metric_changes import ChangeQuery
from ..metric_forecast import ForecastQuery
from ..metric_review import Period
from ..security import Analyst, Engineer, Principal, Viewer, audit
from . import catalog as catalog_routes
from . import mcp

router = APIRouter(prefix="/metric-definitions", tags=["metric definitions"])
DB = Annotated[Session, Depends(get_db)]


def boards(db: Session) -> dict[str, dict[str, dict[str, str]]]:
    """The dashboards that show each metric, by metric name and dashboard id."""
    out: dict[str, dict[str, dict[str, str]]] = {}
    shown = select(DashboardWidget.metric, Dashboard.id, Dashboard.name).join(Dashboard).order_by(Dashboard.name)
    for metric, i, name in db.execute(shown.where(DashboardWidget.metric.is_not(None))):
        out.setdefault(metric["name"], {})[i] = {"id": i, "name": name}
    return out


def _forget_results(db: Session, name: str) -> None:
    """Dashboards must not show the values of another definition until their cache runs out."""
    metrics = db.execute(select(DashboardWidget.id, DashboardWidget.metric).where(DashboardWidget.metric.is_not(None)))
    ids = [i for i, metric in metrics if metric["name"] == name]
    db.execute(delete(DashboardResult).where(DashboardResult.widget_id.in_(ids)))


def _out(db: Session, row: MetricDef) -> dict[str, Any]:
    return _shown(row, boards(db))


def _shown(row: MetricDef, on: dict[str, dict[str, dict[str, str]]]) -> dict[str, Any]:
    return {
        **md.content(row),
        "dashboards": list(on.get(row.name, {}).values()),
        "created_by": row.created_by,
        "created_at": row.created_at,
        "updated_by": row.updated_by,
        "updated_at": row.updated_at,
    }


def _get(db: Session, name: str) -> MetricDef:
    try:
        return md.by_name(db, name)
    except LookupError as e:
        raise HTTPException(404, str(e)) from None


def checked(body: md.MetricIn, p: Principal) -> md.MetricIn:
    """Check a definition against the table as it is now, and have the engine read it."""
    cat = catalog_routes.principal_catalog(p, PROD)

    def table_of(name: str, other: bool = False) -> tuple[str, md.Columns]:
        ns, _, table = name.strip().lower().removeprefix("lakehouse.").partition(".")
        ident = catalog_routes._ident(ns, table)
        try:
            fields = cat.load_table(ident).schema().fields
        except (NoSuchTableError, NoSuchNamespaceError, ForbiddenError):
            raise HTTPException(422, f"Table {ident} not found") from None
        return ident, md.Columns({f.name.lower(): (f.name, str(f.field_type)) for f in fields}, ident, other)

    ident, columns = table_of(body.table)
    named = [table_of(x.table, True) for x in body.lookups]
    lookups = [x.model_copy(update={"table": t}) for x, (t, _) in zip(body.lookups, named, strict=True)]
    try:
        out, probe = md.check(body.model_copy(update={"table": ident, "lookups": lookups}), columns, dict(named))
        mcp.query_service().execute(probe, "read", 1, principal=p)
        for x in out.lookups:
            if mcp.query_service().execute(md.repeated_key(x), "read", 1, principal=p).rows:
                raise md.MetricError(
                    f"{x.key} is not unique in {x.table}. A lookup needs one row per key; group it in a SQL model first"
                )
    except (md.MetricError, SqlRejected) as e:
        raise HTTPException(422, str(e)) from None
    except duckdb.Error as e:
        first = str(e).splitlines()[0]
        if "GROUP BY" in first:
            first = "Every column in the expression must be inside an aggregate, for example sum(amount)"
        raise HTTPException(422, first[:500]) from None
    return out


def _set(row: MetricDef, m: md.MetricIn) -> None:
    for k in md.FIELDS:
        setattr(row, "table_name" if k == "table" else k, m.model_dump()[k])


def _commit(db: Session, name: str) -> None:
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, f"There is already a metric {name}") from None


def _keep(db: Session, row: MetricDef, action: str, by: str) -> None:
    written = (row.updated_by or row.created_by, row.updated_at or row.created_at)
    versions.keep(db, "metric", row.name, md.content(row), written, action, by)


@router.get("")
def list_metrics(p: Viewer, db: DB) -> list[dict[str, Any]]:
    shown = boards(db)
    return [_shown(r, shown) for r in db.scalars(select(MetricDef).order_by(MetricDef.name))]


@router.post("", status_code=201)
def create_metric(body: md.MetricIn, p: Engineer, db: DB) -> dict[str, Any]:
    m = checked(body, p)
    row = MetricDef(created_by=p.username)
    _set(row, m)
    db.add(row)
    _commit(db, m.name)
    audit("metric.create", "allowed", p.username, m.name, m.expression[:500])
    return _out(db, row)


@router.get("/review")
def review_metrics(p: Analyst, period: Period = "week") -> dict[str, Any]:
    """How all metrics did in the last complete period, the unusual ones first (ADR-0108). Runs with the caller's own
    access."""
    return mcp.review_metrics(p, period)


@router.get("/deleted")
def deleted_metrics(p: Engineer, db: DB) -> list[dict[str, Any]]:
    """Deleted metrics that can be restored, with the version to restore."""
    gone = versions.deleted(db, "metric", set(db.scalars(select(MetricDef.name))))
    return [{"name": v.asset, "version_id": v.id, "deleted_by": v.changed_by, "deleted_at": v.changed_at} for v in gone]


@router.put("/{name}")
def update_metric(name: str, body: md.MetricIn, p: Engineer, db: DB) -> dict[str, Any]:
    """Change a definition. The name stays: people, dashboards and prompts refer to it."""
    row = _get(db, name)
    if body.name != row.name:
        raise HTTPException(422, "A metric keeps its name. Create a new one instead")
    if "goal" not in body.model_fields_set and body.time_column:  # a client that does not know goals keeps it
        body = body.model_copy(update={"goal": md.definition(row).goal})
    m = checked(body, p)
    if m.model_dump() == md.content(row):
        return _out(db, row)
    _keep(db, row, "update", p.username)
    _set(row, m)
    _forget_results(db, row.name)
    row.updated_by, row.updated_at = p.username, utcnow()
    db.commit()
    audit("metric.update", "allowed", p.username, m.name, m.expression[:500])
    return _out(db, row)


@router.delete("/{name}", status_code=204)
def delete_metric(name: str, p: Engineer, db: DB) -> Response:
    row = _get(db, name)
    _keep(db, row, "delete", p.username)
    db.delete(row)
    _forget_results(db, row.name)
    db.commit()
    audit("metric.delete", "allowed", p.username, row.name)
    return Response(status_code=204)


@router.get("/{name}/versions")
def metric_versions(name: str, p: Engineer, db: DB) -> list[dict[str, Any]]:
    """What the definition was before each change, the latest first. Also for a deleted metric."""
    row = db.scalar(select(MetricDef).where(MetricDef.name == name))
    out = versions.history(db, "metric", name, md.content(row) if row else None)
    if row is None and not out:
        raise HTTPException(404, f"There is no metric {name!r}")
    return out


@router.post("/{name}/versions/{version_id}/restore")
def restore_metric(name: str, version_id: str, p: Engineer, db: DB) -> dict[str, Any]:
    v = versions.get(db, "metric", name, version_id)
    if v is None:
        raise HTTPException(404, "Version not found")
    m = checked(md.MetricIn(**v.content), p)
    row = db.scalar(select(MetricDef).where(MetricDef.name == name))
    if row is None:
        row = MetricDef(created_by=p.username)
        db.add(row)
    elif md.content(row) == m.model_dump():
        raise HTTPException(409, f"{name} already is this version")
    else:
        _keep(db, row, "restore", p.username)
        row.updated_by, row.updated_at = p.username, utcnow()
    _set(row, m)
    _forget_results(db, name)
    _commit(db, name)
    audit("metric.restore", "allowed", p.username, name, f"version {version_id}")
    return _out(db, row)


@router.post("/{name}/explain")
def explain_metric(name: str, body: ChangeQuery, p: Analyst) -> dict[str, Any]:
    """Which groups made a metric change from one period to another (ADR-0104). Runs with the caller's own access."""
    try:
        return mcp.explain_metric(p, name, body)
    except LookupError as e:
        raise HTTPException(404, str(e)) from None
    except TimeoutError as e:
        raise HTTPException(408, str(e)) from None
    except ValueError as e:
        raise HTTPException(400, str(e)) from None


@router.post("/{name}/forecast")
def forecast_metric(name: str, body: ForecastQuery, p: Analyst) -> dict[str, Any]:
    """What a metric will probably be next, from its own past (ADR-0109). Runs with the caller's own access."""
    try:
        return mcp.forecast_metric(p, name, body)
    except LookupError as e:
        raise HTTPException(404, str(e)) from None
    except TimeoutError as e:
        raise HTTPException(408, str(e)) from None
    except ValueError as e:
        raise HTTPException(400, str(e)) from None


@router.get("/{name}/goal")
def metric_goal(name: str, p: Analyst) -> dict[str, Any]:
    """Whether the metric will reach its goal for the current period (ADR-0111). Runs with the caller's own access."""
    try:
        return mcp.metric_goal(p, name)
    except LookupError as e:
        raise HTTPException(404, str(e)) from None
    except TimeoutError as e:
        raise HTTPException(408, str(e)) from None
    except ValueError as e:
        raise HTTPException(400, str(e)) from None


@router.post("/{name}/query")
def query_metric(name: str, body: md.MetricQuery, p: Analyst, db: DB) -> dict[str, Any]:
    """The values of a metric, with the SQL that gave them. Runs with the caller's own read access."""
    try:
        return mcp.query_metric(p, name, body)
    except LookupError as e:
        raise HTTPException(404, str(e)) from None
    except TimeoutError as e:
        raise HTTPException(408, str(e)) from None
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
