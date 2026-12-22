from __future__ import annotations

import re
from datetime import timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from pyiceberg.exceptions import (
    ForbiddenError,
    NamespaceAlreadyExistsError,
    NoSuchNamespaceError,
    NoSuchTableError,
)
from sqlalchemy import desc, func, select
from sqlalchemy.orm import Session

from ..config import PROD, get_settings
from ..db import CatalogPrincipal, LineageEdge, MaintenanceRecord, PipelineRun, QualityResult, get_db, utcnow
from ..lakehouse import principals
from ..lakehouse.catalog import access_for, layer_of, principal_catalog, scoped_ident, table_detail
from ..lakehouse.polaris import PolarisAdmin
from ..lakehouse.query import CATALOG_ALIAS, query_service
from ..schemas import LineageGraph, ResultSet
from ..security import Admin, Analyst, Engineer, Viewer, audit
from ..usage import table_usage as usage_of
from .lineage import build_graph

router = APIRouter(prefix="/catalog", tags=["catalog"])

IDENT = re.compile(r"^[a-z][a-z0-9_]{0,62}$")
NS_PREFIX = re.compile(r"^(brz|slv|gld|plt|sbx)_[a-z0-9_]+$")


def environment_param(
    environment: str = Query("prod", max_length=16, description="Catalog environment (ADR-0034)"),
) -> str:
    """Validate the ``environment`` query parameter against the configured catalog environments."""
    try:
        get_settings().catalog_for(environment)
    except ValueError as e:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(e)) from None
    return environment


Env = Annotated[str, Depends(environment_param)]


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
def list_namespaces(p: Viewer, env: Env) -> list[NamespaceOut]:
    cat = principal_catalog(p, env)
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
def create_namespace(body: NamespaceIn, p: Engineer, env: Env) -> NamespaceOut:
    if not NS_PREFIX.match(body.name):
        raise HTTPException(422, "Namespace must match (brz|slv|gld|plt|sbx)_<name> in lowercase")
    try:
        principal_catalog(p, env, "write").create_namespace(body.name, body.properties)
    except NamespaceAlreadyExistsError:
        raise HTTPException(409, f"Namespace {body.name} already exists") from None
    audit("catalog.namespace.create", "allowed", p.username, body.name if env == PROD else f"{env}:{body.name}")
    return NamespaceOut(name=body.name, layer=layer_of(body.name), properties=body.properties)


@router.get("/namespaces/{ns}/tables")
def list_tables(ns: str, p: Viewer, env: Env) -> list[dict[str, str]]:
    _ident(ns)
    try:
        tables = principal_catalog(p, env).list_tables(ns)
    except NoSuchNamespaceError:
        raise HTTPException(404, f"Namespace {ns} not found") from None
    return [{"namespace": ns, "name": t[-1], "layer": layer_of(ns)} for t in tables]


def _load(ns: str, table: str, p, env: str = PROD) -> Any:
    ident = _ident(ns, table)
    try:
        return principal_catalog(p, env).load_table(ident)
    except (NoSuchTableError, NoSuchNamespaceError):
        raise HTTPException(404, f"Table {ident} not found") from None


@router.get("/tables/{ns}/{table}")
def get_table(ns: str, table: str, p: Viewer, env: Env) -> dict[str, Any]:
    return {**table_detail(_load(ns, table, p, env)), "environment": env}


class DocsIn(BaseModel):
    comment: str | None = Field(None, max_length=1000, description="Table description; empty removes it")
    columns: dict[str, str] = Field(default_factory=dict, max_length=500, description="Column name to description")
    # The descriptions this change was based on (ADR-0065): refused if someone changed one of them meanwhile.
    expected: dict[str, str] | None = Field(None, max_length=501, description="Column to old text; '' is the table")


def upstream_of(db: Session, env: str, ns: str, table: str) -> list[str]:
    """Names of the tables a table was last built from, from recorded lineage (most recent first, deduplicated)."""
    ident = scoped_ident(env, _ident(ns, table))
    edges = db.scalars(select(LineageEdge).where(LineageEdge.target == ident).order_by(desc(LineageEdge.at))).all()
    return list(dict.fromkeys(e.source for e in edges))[:10]


@router.put("/tables/{ns}/{table}/docs")
def set_docs(ns: str, table: str, body: DocsIn, p: Engineer, env: Env) -> dict[str, Any]:
    """Set the table description and column descriptions in one Iceberg commit (ADR-0046). Only metadata
    changes: no data files are written."""
    ident = _ident(ns, table)
    try:
        tbl = principal_catalog(p, env, "write").load_table(ident)
    except (NoSuchTableError, NoSuchNamespaceError):
        raise HTTPException(404, f"Table {ident} not found") from None
    names = {f.name for f in tbl.schema().fields}
    unknown = sorted(set(body.columns) - names)
    if unknown:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"Unknown columns: {', '.join(unknown[:5])}")
    too_long = sorted(k for k, v in body.columns.items() if len(v) > 500)
    if too_long:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, f"Descriptions over 500 characters: {', '.join(too_long[:5])}"
        )
    current = {f.name: f.doc or "" for f in tbl.schema().fields}
    before = {**current, "": tbl.properties.get("comment", "")}
    stale = sorted(k or "the table" for k, v in (body.expected or {}).items() if before.get(k) != v)
    if stale:
        raise HTTPException(409, f"Descriptions changed since this draft: {', '.join(stale[:5])}; ask for a new draft")
    changed = {k: v.strip() for k, v in body.columns.items() if v.strip() != current[k]}
    with tbl.transaction() as tx:
        if body.comment is not None:
            if body.comment.strip():
                tx.set_properties(comment=body.comment.strip())
            elif "comment" in tbl.properties:
                tx.remove_properties("comment")
        if changed:
            with tx.update_schema() as us:
                for name, doc in changed.items():
                    us.update_column(name, doc=doc)
    audit(
        "catalog.docs",
        "allowed",
        p.username,
        f"{env}:{ident}",
        f"comment={'set' if body.comment is not None else 'kept'} columns={len(changed)}",
    )
    return {**table_detail(tbl.refresh()), "environment": env}


@router.get("/tables/{ns}/{table}/preview", response_model=ResultSet)
def preview(
    ns: str,
    table: str,
    p: Analyst,
    env: Env,
    limit: int = Query(100, ge=1, le=1000),
    snapshot_id: int | None = None,
) -> ResultSet:
    _load(ns, table, p, env)
    at = f" AT (VERSION => {int(snapshot_id)})" if snapshot_id is not None else ""
    sql = f"SELECT * FROM {CATALOG_ALIAS}.{ns}.{table}{at} LIMIT {limit}"
    res = query_service().execute(sql, access_for(p), limit, environment=env, principal=p)
    return ResultSet(columns=res.columns, rows=res.rows, row_count=res.row_count)  # type: ignore[arg-type]


@router.get("/tables/{ns}/{table}/profile")
def profile(ns: str, table: str, p: Analyst, env: Env) -> dict[str, Any]:
    _load(ns, table, p, env)
    cur = query_service().cursor(access_for(p), env, p)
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
    ns: str,
    table: str,
    p: Viewer,
    env: Env,
    db: Annotated[Session, Depends(get_db)],
    limit: int = Query(50, le=500),
) -> list[dict[str, Any]]:
    ident = scoped_ident(env, _ident(ns, table))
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


MAX_QUALITY_ISSUES = 100


@router.get("/quality-issues")
def quality_issues(
    p: Viewer,
    env: Env,
    db: Annotated[Session, Depends(get_db)],
    days: int = Query(30, ge=1, le=365, description="Only checks that ran in the last N days"),
) -> list[dict[str, Any]]:
    """Checks whose latest result did not pass, across all tables the caller can see (ADR-0066): failures first, then
    warnings, newest first. ``since`` is when the check started to go wrong."""
    prefix = "" if env == PROD else f"{env}:"
    latest = select(func.max(QualityResult.id)).group_by(QualityResult.table_ident, QualityResult.check)
    scope = (
        QualityResult.table_ident.startswith(prefix, autoescape=True)
        if prefix
        else ~QualityResult.table_ident.contains(":")
    )
    rows = db.execute(
        select(QualityResult, PipelineRun.pipeline)
        .outerjoin(PipelineRun, PipelineRun.id == QualityResult.run_id)
        .where(QualityResult.id.in_(latest), QualityResult.status != "passed", scope)
        .where(QualityResult.at >= utcnow() - timedelta(days=days))
        .order_by(QualityResult.status != "failed", desc(QualityResult.id))
    ).all()
    cat, visible = principal_catalog(p, env), {}
    out: list[dict[str, Any]] = []
    for r, pipeline in rows:
        ident = r.table_ident.removeprefix(prefix)
        if ident not in visible:  # a dropped table's last result is not an issue any more
            try:
                visible[ident] = cat.table_exists(ident)
            except ForbiddenError:
                visible[ident] = False
        if not visible[ident]:
            continue
        same = (QualityResult.table_ident == r.table_ident, QualityResult.check == r.check)
        passed = db.scalar(select(func.max(QualityResult.id)).where(*same, QualityResult.status == "passed")) or 0
        since = db.scalar(select(func.min(QualityResult.at)).where(*same, QualityResult.id > passed))
        ns, table = ident.split(".", 1)
        out.append(
            {
                "namespace": ns,
                "table": table,
                "check": r.check,
                "status": r.status,
                "observed": r.observed,
                "expected": r.expected,
                "at": r.at,
                "since": since,
                "run_id": r.run_id,
                "pipeline": pipeline,
            }
        )
        if len(out) == MAX_QUALITY_ISSUES:
            break
    return out


@router.get("/tables/{ns}/{table}/maintenance")
def maintenance(
    ns: str,
    table: str,
    p: Viewer,
    env: Env,
    db: Annotated[Session, Depends(get_db)],
    limit: int = Query(20, ge=1, le=200),
) -> dict[str, Any]:
    """Maintenance view of a table (ADR-0021): snapshot/file statistics and recent maintenance operations.
    Running maintenance is a ``table_maintenance`` pipeline run (engineers)."""
    from .. import maintenance as mt

    ident = scoped_ident(env, _ident(ns, table))
    stats = mt.table_stats(_load(ns, table, p, env))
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
def table_lineage(ns: str, table: str, p: Viewer, env: Env, db: Annotated[Session, Depends(get_db)]) -> LineageGraph:
    ident = scoped_ident(env, _ident(ns, table))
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


@router.get("/tables/{ns}/{table}/usage")
def table_usage(
    ns: str,
    table: str,
    p: Viewer,
    db: Annotated[Session, Depends(get_db)],
    column: str | None = Query(None, max_length=255, description="Only what uses this column, or may use it"),
) -> dict[str, Any]:
    """The SQL models, dashboards, saved queries and pipelines that read a table, with the columns they name
    (ADR-0068). ``columns`` is null when all of them are read or it is not known. A table that is not there (not
    built yet, or dropped) can still have uses."""
    ident = _ident(ns, table)
    try:
        columns = [f.name for f in principal_catalog(p, PROD).load_table(ident).schema().fields]
    except (NoSuchTableError, NoSuchNamespaceError):
        columns = None
    if columns is not None and column and column.lower() not in {c.lower() for c in columns}:
        raise HTTPException(404, f"Column {column} not found in {ident}")
    return {"table": ident, "exists": columns is not None, "used_by": usage_of(db, p, ident, columns, column)}


@router.get("/tables/{ns}/{table}/access")
def access(ns: str, table: str, p: Viewer, env: Env) -> dict[str, Any]:
    _ident(ns, table)
    s = get_settings()
    catalog = s.catalog_for(env)
    admin = PolarisAdmin()
    grants = []
    for role, platform_roles in (
        ("lakehouse_writer", ["admin", "engineer"]),
        ("lakehouse_reader", ["analyst", "viewer"]),
    ):
        privs = sorted({g.get("privilege", "") for g in admin.list_grants(catalog, role)})
        grants.append(
            {"role": role, "platform_roles": platform_roles, "scope": f"catalog {catalog}", "privileges": privs}
        )
    per_user = get_settings().catalog_user_principals
    return {
        "enforced_by": "polaris",
        # The Polaris identity this caller's interactive requests use (ADR-0035).
        "principal": principals.principal_name(p.id)
        if per_user
        else ("olh_writer" if p.has_role("engineer") else "olh_reader"),
        "principal_role": "olh_writers" if p.has_role("engineer") else "olh_readers",
        "grants": grants,
        "note": "Privileges are enforced by the Polaris catalog for every engine (DuckDB, PyIceberg, …) and "
        "data files are read with short-lived credentials vended per table. Row-level security and "
        "column masking are NOT implemented yet.",
    }


@router.get("/search")
def search(p: Viewer, env: Env, q: str = Query(min_length=1, max_length=100)) -> list[dict[str, Any]]:
    needle = q.lower()
    cat = principal_catalog(p, env)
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


@router.get("/semantic-search")
def semantic_search(
    p: Viewer, env: Env, q: str = Query(min_length=2, max_length=500), limit: int = Query(10, ge=1, le=50)
) -> list[dict[str, Any]]:
    """Tables ranked by meaning (ADR-0049): a local embedding model compares the question with each table's name,
    description and column descriptions. Only tables the caller's catalog lists are searched. No rows are read."""
    from .. import llm, semantic

    try:
        return semantic.search(principal_catalog(p, env), q, limit)
    except llm.ModelUnavailable as e:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(e)) from None


# ------------------------------------------------------------------ environments (ADR-0034)


@router.get("/environments")
def environments(p: Viewer) -> list[dict[str, Any]]:
    """Catalog environments: ``prod`` (the main catalog) and the configured extras such as dev and test."""
    s = get_settings()
    return [
        {
            "name": e,
            "catalog": s.catalog_for(e),
            "default": e == PROD,
            "promote_requires": "admin" if e == PROD else "engineer",
        }
        for e in s.environments
    ]


class PromoteIn(BaseModel):
    namespace: str = Field(min_length=1, max_length=63)
    table: str = Field(min_length=1, max_length=63)
    from_environment: str = Field(min_length=1, max_length=16)
    to_environment: str = Field(PROD, min_length=1, max_length=16)


@router.post("/promote")
def promote(body: PromoteIn, p: Engineer, db: Annotated[Session, Depends(get_db)]) -> dict[str, Any]:
    """Copy the current snapshot of a table from one environment into another (ADR-0034).

    The target table is created with the source schema and partition spec if it does not exist, otherwise
    its schema is widened (union by name) and its contents replaced in one Iceberg overwrite commit, so
    readers of the target never see a partial promotion. Promoting into prod needs the admin role."""
    s = get_settings()
    src_env, dst_env = body.from_environment, body.to_environment
    for e in (src_env, dst_env):
        try:
            s.catalog_for(e)
        except ValueError as err:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(err)) from None
    ident = _ident(body.namespace, body.table)
    target_ref = f"{dst_env}:{ident}"
    if src_env == dst_env:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Source and target environment are the same")
    if dst_env == PROD and not p.has_role("admin"):
        audit("catalog.promote", "denied", p.username, target_ref, "promoting into prod requires admin")
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Promoting into prod requires the admin role")

    try:
        src = principal_catalog(p, src_env, "write").load_table(ident)
    except (NoSuchTableError, NoSuchNamespaceError):
        raise HTTPException(404, f"Table {ident} not found in {src_env}") from None
    snap = src.current_snapshot()
    if snap is None:
        raise HTTPException(status.HTTP_409_CONFLICT, f"{src_env}:{ident} has no snapshot to promote")
    data = src.scan(snapshot_id=snap.snapshot_id).to_arrow()
    marker = {"olh.promoted_from": f"{src_env}:{ident}@{snap.snapshot_id}", "olh.promoted_by": p.username}

    dst_cat = principal_catalog(p, dst_env, "write")
    try:
        dst_cat.create_namespace(body.namespace)
    except NamespaceAlreadyExistsError:
        pass
    created = False
    try:
        dst = dst_cat.load_table(ident)
    except NoSuchTableError:
        props = {k: v for k, v in src.properties.items() if not k.startswith("olh.promoted_")}
        dst = dst_cat.create_table(
            ident, schema=src.schema(), partition_spec=src.spec(), sort_order=src.sort_order(), properties=props
        )
        created = True
    with dst.transaction() as tx:
        if not created:
            with tx.update_schema() as us:
                us.union_by_name(src.schema())
        tx.overwrite(data)
        tx.set_properties(marker)
    dst = dst.refresh()
    new_snap = dst.current_snapshot()

    db.add(
        LineageEdge(
            source=scoped_ident(src_env, ident),
            target=scoped_ident(dst_env, ident),
            pipeline="catalog.promote",
            step=f"{src_env}->{dst_env}",
            run_id="-",
        )
    )
    db.commit()
    audit("catalog.promote", "allowed", p.username, f"{src_env}:{ident} -> {target_ref} ({data.num_rows} rows)")
    return {
        "table": ident,
        "from_environment": src_env,
        "to_environment": dst_env,
        "source_snapshot_id": str(snap.snapshot_id),
        "snapshot_id": str(new_snap.snapshot_id) if new_snap else None,
        "rows": data.num_rows,
        "created": created,
    }


@router.get("/principals")
def catalog_principals(p: Admin, db: Annotated[Session, Depends(get_db)]) -> list[dict[str, Any]]:
    """Polaris principals of users and service accounts (ADR-0035); secrets are never returned."""
    rows = db.scalars(select(CatalogPrincipal).order_by(CatalogPrincipal.owner_name)).all()
    return [
        {
            "owner": r.owner_name,
            "principal": r.principal,
            "principal_roles": [x for x in r.roles.split(",") if x],
            "created_at": r.created_at,
            "last_used_at": r.last_used_at,
        }
        for r in rows
    ]
