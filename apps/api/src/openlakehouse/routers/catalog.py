from __future__ import annotations

import re
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from pyiceberg.exceptions import (
    ForbiddenError,
    NamespaceAlreadyExistsError,
    NoSuchNamespaceError,
    NoSuchTableError,
)
from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import LineageEdge, MaintenanceRecord, QualityResult, get_db
from ..lakehouse.catalog import access_for, get_catalog, layer_of, table_detail
from ..lakehouse.polaris import PolarisAdmin
from ..lakehouse.query import CATALOG_ALIAS, query_service
from ..schemas import LineageGraph, ResultSet
from ..security import Analyst, Engineer, Viewer, audit
from .lineage import build_graph

router = APIRouter(prefix="/catalog", tags=["catalog"])

IDENT = re.compile(r"^[a-z][a-z0-9_]{0,62}$")
NS_PREFIX = re.compile(r"^(brz|slv|gld|plt|sbx)_[a-z0-9_]+$")


def _ident(*parts: str) -> str:
    for p in parts:
        if not IDENT.match(p):
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"Invalid identifier: {p!r}")
    return ".".join(parts)


class NamespaceOut(BaseModel):
    name: str
    layer: str
    properties: dict[str, str]


class NamespaceIn(BaseModel):
    name: str = Field(min_length=5, max_length=63)
    properties: dict[str, str] = Field(default_factory=dict)


@router.get("/namespaces", response_model=list[NamespaceOut])
def list_namespaces(p: Viewer) -> list[NamespaceOut]:
    cat = get_catalog(access_for(p))
    out = []
    for ns in cat.list_namespaces():
        name = ".".join(ns)
        try:
            props = cat.load_namespace_properties(ns)
        except ForbiddenError:
            props = {}
        out.append(NamespaceOut(name=name, layer=layer_of(name), properties=dict(props)))
    return sorted(out, key=lambda n: ("brz slv gld plt sbx".find(n.name[:3]) % 99, n.name))


@router.post("/namespaces", response_model=NamespaceOut, status_code=201)
def create_namespace(body: NamespaceIn, p: Engineer) -> NamespaceOut:
    if not NS_PREFIX.match(body.name):
        raise HTTPException(422, "Namespace must match (brz|slv|gld|plt|sbx)_<name> in lowercase")
    try:
        get_catalog("write").create_namespace(body.name, body.properties)
    except NamespaceAlreadyExistsError:
        raise HTTPException(409, f"Namespace {body.name} already exists") from None
    audit("catalog.namespace.create", "allowed", p.username, body.name)
    return NamespaceOut(name=body.name, layer=layer_of(body.name), properties=body.properties)


@router.get("/namespaces/{ns}/tables")
def list_tables(ns: str, p: Viewer) -> list[dict[str, str]]:
    _ident(ns)
    try:
        tables = get_catalog(access_for(p)).list_tables(ns)
    except NoSuchNamespaceError:
        raise HTTPException(404, f"Namespace {ns} not found") from None
    return [{"namespace": ns, "name": t[-1], "layer": layer_of(ns)} for t in tables]


def _load(ns: str, table: str, p) -> Any:
    ident = _ident(ns, table)
    try:
        return get_catalog(access_for(p)).load_table(ident)
    except (NoSuchTableError, NoSuchNamespaceError):
        raise HTTPException(404, f"Table {ident} not found") from None


@router.get("/tables/{ns}/{table}")
def get_table(ns: str, table: str, p: Viewer) -> dict[str, Any]:
    return table_detail(_load(ns, table, p))


@router.get("/tables/{ns}/{table}/preview", response_model=ResultSet)
def preview(
    ns: str, table: str, p: Analyst, limit: int = Query(100, ge=1, le=1000), snapshot_id: int | None = None
) -> ResultSet:
    _load(ns, table, p)
    at = f" AT (VERSION => {int(snapshot_id)})" if snapshot_id is not None else ""
    res = query_service().execute(f"SELECT * FROM {CATALOG_ALIAS}.{ns}.{table}{at} LIMIT {limit}", access_for(p), limit)
    return ResultSet(columns=res.columns, rows=res.rows, row_count=res.row_count)  # type: ignore[arg-type]


@router.get("/tables/{ns}/{table}/profile")
def profile(ns: str, table: str, p: Analyst) -> dict[str, Any]:
    _load(ns, table, p)
    cur = query_service().cursor(access_for(p))
    try:
        rows = cur.execute(f"SUMMARIZE {CATALOG_ALIAS}.{ns}.{table}").fetchall()
        cols = [d[0] for d in cur.description]
    finally:
        cur.close()
    out = []
    row_count = 0
    for r in rows:
        d = dict(zip(cols, r, strict=True))
        row_count = int(d.get("count") or 0)
        nulls_pct = float(d.get("null_percentage") or 0)
        out.append(
            {
                "name": d["column_name"],
                "type": d["column_type"],
                "null_count": round(row_count * nulls_pct / 100),
                "distinct_approx": d.get("approx_unique"),
                "min": None if d.get("min") is None else str(d["min"]),
                "max": None if d.get("max") is None else str(d["max"]),
                "mean": None if d.get("avg") is None else str(d["avg"]),
            }
        )
    return {"row_count": row_count, "columns": out}


@router.get("/tables/{ns}/{table}/quality")
def quality(
    ns: str, table: str, p: Viewer, db: Annotated[Session, Depends(get_db)], limit: int = Query(50, le=500)
) -> list[dict[str, Any]]:
    ident = _ident(ns, table)
    rows = db.scalars(
        select(QualityResult).where(QualityResult.table_ident == ident).order_by(desc(QualityResult.at)).limit(limit)
    ).all()
    return [
        {
            "check": r.check,
            "status": r.status,
            "observed": r.observed,
            "expected": r.expected,
            "run_id": r.run_id,
            "at": r.at,
        }
        for r in rows
    ]


@router.get("/tables/{ns}/{table}/maintenance")
def maintenance(
    ns: str, table: str, p: Viewer, db: Annotated[Session, Depends(get_db)], limit: int = Query(20, ge=1, le=200)
) -> dict[str, Any]:
    """Maintenance view of a table (ADR-0021): snapshot/file statistics and recent maintenance operations.
    Running maintenance is a ``table_maintenance`` pipeline run (engineers)."""
    from .. import maintenance as mt

    ident = _ident(ns, table)
    stats = mt.table_stats(_load(ns, table, p))
    rows = db.scalars(
        select(MaintenanceRecord)
        .where(MaintenanceRecord.table_ident == ident)
        .order_by(desc(MaintenanceRecord.at))
        .limit(limit)
    ).all()
    history = [
        {
            "operation": r.operation,
            "dry_run": r.dry_run,
            "status": r.status,
            "run_id": r.run_id,
            "at": r.at,
            "detail": r.detail,
        }
        for r in rows
    ]
    last = next((h for h in history if not h["dry_run"] and h["status"] == "succeeded"), None)
    return {
        "table": ident,
        **stats,
        "last_maintenance": last,
        "history": history,
        "orphan_min_age_s": get_settings().orphan_min_age_s,
        "pipeline": "table_maintenance",
        "can_run": p.has_role("engineer"),
    }


@router.get("/tables/{ns}/{table}/lineage", response_model=LineageGraph)
def table_lineage(ns: str, table: str, p: Viewer, db: Annotated[Session, Depends(get_db)]) -> LineageGraph:
    ident = _ident(ns, table)
    edges = db.scalars(select(LineageEdge).order_by(desc(LineageEdge.at))).all()
    # walk upstream and downstream from the table
    keep: set[int] = set()
    for direction in ("up", "down"):
        frontier, seen = {ident}, {ident}
        while frontier:
            nxt = set()
            for e in edges:
                a, b = (e.target, e.source) if direction == "up" else (e.source, e.target)
                if a in frontier:
                    keep.add(e.id)
                    if b not in seen:
                        seen.add(b)
                        nxt.add(b)
            frontier = nxt
    return build_graph([e for e in edges if e.id in keep])


@router.get("/tables/{ns}/{table}/access")
def access(ns: str, table: str, p: Viewer) -> dict[str, Any]:
    _ident(ns, table)
    s = get_settings()
    admin = PolarisAdmin()
    grants = []
    for role, platform_roles in (
        ("lakehouse_writer", ["admin", "engineer"]),
        ("lakehouse_reader", ["analyst", "viewer"]),
    ):
        privs = sorted({g.get("privilege", "") for g in admin.list_grants(s.catalog, role)})
        grants.append(
            {"role": role, "platform_roles": platform_roles, "scope": f"catalog {s.catalog}", "privileges": privs}
        )
    return {
        "enforced_by": "polaris",
        "grants": grants,
        "note": "Privileges are enforced by the Polaris catalog for every engine (DuckDB, PyIceberg, …) and "
        "data files are read with short-lived credentials vended per table. Row-level security and "
        "column masking are NOT implemented yet.",
    }


@router.get("/search")
def search(p: Viewer, q: str = Query(min_length=1, max_length=100)) -> list[dict[str, Any]]:
    needle = q.lower()
    cat = get_catalog(access_for(p))
    hits: list[dict[str, Any]] = []
    for ns_t in cat.list_namespaces():
        ns = ".".join(ns_t)
        if needle in ns:
            hits.append({"kind": "namespace", "namespace": ns})
        for t in cat.list_tables(ns):
            name = t[-1]
            if needle in name:
                hits.append({"kind": "table", "namespace": ns, "table": name})
            try:
                schema = cat.load_table(f"{ns}.{name}").schema()
            except Exception:  # noqa: BLE001,S112 — a single unreadable table must not break search
                continue
            for f in schema.fields:
                if needle in f.name.lower() or (f.doc and needle in f.doc.lower()):
                    hits.append(
                        {"kind": "column", "namespace": ns, "table": name, "column": f.name, "type": str(f.field_type)}
                    )
            if len(hits) > 200:
                return hits
    return hits
