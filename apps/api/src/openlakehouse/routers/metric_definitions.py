"""Metrics that are defined once and asked for by name (ADR-0096)."""

from __future__ import annotations

from typing import Annotated, Any

import duckdb
from fastapi import APIRouter, Depends, HTTPException, Response
from pyiceberg.exceptions import ForbiddenError, NoSuchNamespaceError, NoSuchTableError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .. import metric_defs as md
from .. import versions
from ..config import PROD
from ..db import MetricDef, get_db, utcnow
from ..lakehouse.query import SqlRejected
from ..security import Analyst, Engineer, Principal, Viewer, audit
from . import catalog as catalog_routes
from . import mcp

router = APIRouter(prefix="/metric-definitions", tags=["metric definitions"])
DB = Annotated[Session, Depends(get_db)]


def _out(row: MetricDef) -> dict[str, Any]:
    return {
        **md.content(row),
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


def _checked(body: md.MetricIn, p: Principal) -> md.MetricIn:
    """Check a definition against the table as it is now, and have the engine read it."""
    ns, _, table = body.table.strip().lower().partition(".")
    ident = catalog_routes._ident(ns, table)
    try:
        fields = catalog_routes.principal_catalog(p, PROD).load_table(ident).schema().fields
    except (NoSuchTableError, NoSuchNamespaceError, ForbiddenError):
        raise HTTPException(422, f"Table {ident} not found") from None
    columns = md.Columns({f.name.lower(): (f.name, str(f.field_type)) for f in fields})
    try:
        out, probe = md.check(body.model_copy(update={"table": ident}), columns)
        mcp.query_service().execute(probe, "read", 1, principal=p)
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
        setattr(row, "table_name" if k == "table" else k, getattr(m, k))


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
    return [_out(r) for r in db.scalars(select(MetricDef).order_by(MetricDef.name))]


@router.post("", status_code=201)
def create_metric(body: md.MetricIn, p: Engineer, db: DB) -> dict[str, Any]:
    m = _checked(body, p)
    row = MetricDef(created_by=p.username)
    _set(row, m)
    db.add(row)
    _commit(db, m.name)
    audit("metric.create", "allowed", p.username, m.name, m.expression[:500])
    return _out(row)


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
    m = _checked(body, p)
    if m.model_dump() == md.content(row):
        return _out(row)
    _keep(db, row, "update", p.username)
    _set(row, m)
    row.updated_by, row.updated_at = p.username, utcnow()
    db.commit()
    audit("metric.update", "allowed", p.username, m.name, m.expression[:500])
    return _out(row)


@router.delete("/{name}", status_code=204)
def delete_metric(name: str, p: Engineer, db: DB) -> Response:
    row = _get(db, name)
    _keep(db, row, "delete", p.username)
    db.delete(row)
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
    m = _checked(md.MetricIn(**v.content), p)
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
    _commit(db, name)
    audit("metric.restore", "allowed", p.username, name, f"version {version_id}")
    return _out(row)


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
