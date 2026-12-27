from __future__ import annotations

import io
import re
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Annotated, Any, Literal

import duckdb
import pyarrow.csv as pacsv
import pyarrow.parquet as pq
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from .. import checked, integrations, metrics, series_forecast
from ..config import get_settings
from ..db import QueryHistory, SavedQuery, get_db, session_scope, utcnow
from ..lakehouse.catalog import access_for, principal_catalog, remember_columns
from ..lakehouse.query import CATALOG_ALIAS, SqlRejected, query_service
from ..lakehouse.restricted import visible_tables, why_denied
from ..lakehouse.trino_engine import READ_STATEMENT_TYPES, TrinoFailure, trino_service
from ..schemas import QueryHistoryOut, history_out
from ..security import Analyst, Engineer, audit

router = APIRouter(prefix="/sql", tags=["sql"])

QID = re.compile(r"^[A-Za-z0-9-]{8,64}$")


class ExecuteIn(BaseModel):
    sql: str = Field(min_length=1, max_length=100_000)
    engine: Literal["duckdb", "trino"] = "duckdb"
    limit: int = Field(1000, ge=1, le=10_000)
    query_id: str | None = Field(None, description="Client-generated id, lets the client cancel the query")
    environment: str = Field("prod", min_length=1, max_length=16, description="Catalog environment (ADR-0034)")


@router.get("/engines")
def engines(p: Analyst) -> list[dict[str, Any]]:
    tr = integrations.status()["trino"]
    write = access_for(p) == "write"
    return [
        {
            "name": "duckdb",
            "available": True,
            "default": True,
            "dialect": "duckdb",
            "catalogs": [CATALOG_ALIAS],
            "writes": write,
            "description": "DuckDB (in-process) on Iceberg tables via the Polaris REST catalog",
        },
        {
            "name": "trino",
            "available": bool(tr["configured"] and tr["reachable"]),
            "configured": tr["configured"],
            "version": tr["version"],
            "error": tr["error"] if tr["configured"] else None,
            "default": False,
            "dialect": "trino",
            "catalogs": [CATALOG_ALIAS],
            "writes": write,
            "description": "Trino distributed SQL (full profile) on the same Iceberg tables; read-only catalog "
            "for analysts, writes through the writer catalog for engineers",
        },
    ]


def _available(engine: str) -> None:
    if engine == "trino" and not trino_service().configured():
        raise HTTPException(400, "Engine 'trino' is not available in this deployment (full profile only)")


def _environment(env: str, engine: str = "duckdb") -> str:
    """Validate a catalog environment (ADR-0034); only DuckDB attaches non-prod catalogs."""
    try:
        get_settings().catalog_for(env)
    except ValueError as e:
        raise HTTPException(422, str(e)) from None
    if env != "prod" and engine != "duckdb":
        raise HTTPException(400, f"Engine '{engine}' only serves the prod catalog; use DuckDB for {env}")
    return env


def _tag(env: str) -> str:
    return "" if env == "prod" else f"@{env}"


@router.post("/execute")
async def execute(body: ExecuteIn, p: Analyst) -> dict[str, Any]:
    _available(body.engine)
    env = _environment(body.environment, body.engine)
    if body.query_id and not QID.match(body.query_id):
        raise HTTPException(422, "query_id must be 8-64 chars [A-Za-z0-9-]")
    access = access_for(p)
    with session_scope() as db:
        hist = QueryHistory(sql=body.sql, engine=body.engine, username=p.username, status="running")
        if body.query_id:
            hist.id = body.query_id
        db.add(hist)
        db.commit()
        qid = hist.id
    status, err, res = "failed", None, None
    t0 = time.perf_counter()
    try:
        if body.engine == "trino":
            res = await run_in_threadpool(trino_service().execute, body.sql, access, body.limit, qid, None, p.username)
        else:
            res = await run_in_threadpool(
                query_service().execute, body.sql, access, body.limit, qid, None, None, env, p
            )
        status = "succeeded"
    except SqlRejected as e:
        err = str(e)
        audit("sql.execute", "denied", p.username, f"[{body.engine}{_tag(env)}] {body.sql[:480]}", err)
        raise HTTPException(
            403 if "require" in err or "not permitted" in err or "must target" in err else 400, err
        ) from None
    except TimeoutError as e:
        status, err = "cancelled", str(e)
        raise HTTPException(408, err) from None
    except duckdb.Error as e:
        err = str(e).split("\n\nLINE")[0][:2000]
        # Polaris rejecting a commit for a read-only principal surfaces here as an engine error.
        if "Forbidden" in err or "403" in err or "not authorized" in err.lower():
            audit("sql.execute", "denied", p.username, body.sql[:500], err[:500])
            raise HTTPException(403, why_denied(body.sql) or err) from None
        raise HTTPException(400, err) from None
    except TrinoFailure as e:
        err = str(e)
        if e.denied:
            audit("sql.execute", "denied", p.username, f"[trino] {body.sql[:490]}", err[:500])
            raise HTTPException(403, why_denied(body.sql) or err) from None
        raise HTTPException(400, err) from None
    finally:
        metrics.observe_sql(body.engine, status, time.perf_counter() - t0)
        with session_scope() as db:
            h = db.get(QueryHistory, qid)
            if h is not None:
                h.status, h.error = status, err
                if res is not None:
                    h.elapsed_ms, h.row_count = res.elapsed_ms, res.row_count
                db.commit()
    if res.statement_type not in READ_STATEMENT_TYPES:
        audit("sql.write", "allowed", p.username, f"[{res.engine}{_tag(env)}] {body.sql[:480]}")
    return {
        "query_id": res.query_id,
        "engine": res.engine,
        "columns": res.columns,
        "rows": res.rows,
        "row_count": res.row_count,
        "truncated": res.truncated,
        "elapsed_ms": res.elapsed_ms,
        "statement_type": res.statement_type,
        "environment": env,
    }


class ForecastIn(BaseModel):
    columns: list[str] = Field(min_length=2, max_length=2000)
    rows: list[list[Any]] = Field(max_length=series_forecast.MAX_POINTS)
    periods: int | None = Field(None, ge=1, le=series_forecast.MAX_AHEAD)


@router.post("/forecast")
def forecast_rows(body: ForecastIn, p: Analyst) -> dict[str, Any]:
    """What comes next in a result that the caller has already (ADR-0165). Nothing is queried or stored."""
    if any(len(r) != len(body.columns) for r in body.rows):
        raise HTTPException(422, "Each row needs one value for each column")
    try:
        return series_forecast.forecast(body.columns, body.rows, body.periods, utcnow().date())
    except series_forecast.SeriesError as e:
        raise HTTPException(422, f"No forecast: {e}") from None


@router.post("/{query_id}/cancel")
def cancel(query_id: str, p: Analyst, db: Annotated[Session, Depends(get_db)]) -> dict[str, bool]:
    h = db.get(QueryHistory, query_id)
    if h is None:
        raise HTTPException(404, "Unknown query")
    if h.username != p.username and not p.has_role("admin"):
        raise HTTPException(403, "Only the query owner or an admin can cancel it")
    svc = trino_service() if h.engine == "trino" else query_service()
    return {"cancelled": svc.cancel(query_id)}


@router.get("/history", response_model=list[QueryHistoryOut])
def history(
    p: Analyst, db: Annotated[Session, Depends(get_db)], limit: int = Query(50, ge=1, le=500)
) -> list[QueryHistoryOut]:
    q = select(QueryHistory).order_by(desc(QueryHistory.started_at)).limit(limit)
    if not p.has_role("admin"):
        q = q.where(QueryHistory.username == p.username)
    return [history_out(h) for h in db.scalars(q)]


class SavedIn(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    sql: str = Field(min_length=1, max_length=100_000)
    description: str = ""


def _saved(s: SavedQuery) -> dict[str, Any]:
    return {
        "id": s.id,
        "name": s.name,
        "sql": s.sql,
        "description": s.description,
        "created_by": s.created_by,
        "created_at": s.created_at,
        "updated_at": s.updated_at,
        "question": s.question,
        "checked_by": s.checked_by,
        "checked_at": s.checked_at,
    }


def _unchecked(s: SavedQuery) -> None:
    s.question = s.checked_by = s.checked_at = None


@router.get("/saved")
def list_saved(p: Analyst, db: Annotated[Session, Depends(get_db)]) -> list[dict[str, Any]]:
    return [_saved(s) for s in db.scalars(select(SavedQuery).order_by(SavedQuery.name))]


@router.post("/saved", status_code=201)
def create_saved(body: SavedIn, p: Analyst, db: Annotated[Session, Depends(get_db)]) -> dict[str, Any]:
    s = SavedQuery(name=body.name, sql=body.sql, description=body.description, created_by=p.username)
    db.add(s)
    db.commit()
    return _saved(s)


class SavedPatch(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=128)
    sql: str | None = Field(None, min_length=1, max_length=100_000)
    description: str | None = None


@router.patch("/saved/{saved_id}")
def update_saved(
    saved_id: str, body: SavedPatch, p: Analyst, db: Annotated[Session, Depends(get_db)]
) -> dict[str, Any]:
    """Owner (or admin) edits a saved query. Dashboards that use it pick the new SQL up at their next refresh,
    where it is checked again (ADR-0020). New SQL is no longer the checked answer to a question (ADR-0113)."""
    s = db.get(SavedQuery, saved_id)
    if s is None:
        raise HTTPException(404, "Not found")
    if s.created_by != p.username and not p.has_role("admin"):
        raise HTTPException(403, "Only the owner or an admin can change a saved query")
    if body.sql is not None and checked.plain(body.sql) != checked.plain(s.sql):
        _unchecked(s)
    for k, v in body.model_dump(exclude_unset=True).items():
        if v is not None:
            setattr(s, k, v)
    s.updated_at = utcnow()
    db.commit()
    audit("sql.saved.update", "allowed", p.username, f"saved query {s.id}", s.name)
    return _saved(s)


@router.get("/saved/broken")
def broken_saved(p: Engineer) -> list[dict[str, str]]:
    """Checked queries that the engine cannot plan any more (ADR-0113)."""
    return checked.broken(p)


class QuestionIn(BaseModel):
    question: str = Field(min_length=1, max_length=1000, description="The question that the query answers")


@router.put("/saved/{saved_id}/question")
def check_saved(
    saved_id: str, body: QuestionIn, p: Engineer, db: Annotated[Session, Depends(get_db)]
) -> dict[str, Any]:
    """Confirm that a saved query is the right way to answer a question. The assistant then uses it (ADR-0113)."""
    s = db.get(SavedQuery, saved_id)
    if s is None:
        raise HTTPException(404, "Not found")
    try:
        s.question = checked.check(p, body.question, s.sql)
    except ValueError as e:
        raise HTTPException(422, str(e)) from None
    s.checked_by, s.checked_at = p.username, utcnow()
    db.commit()
    audit("sql.saved.check", "allowed", p.username, f"saved query {s.id}", s.question)
    return _saved(s)


@router.delete("/saved/{saved_id}/question")
def uncheck_saved(saved_id: str, p: Engineer, db: Annotated[Session, Depends(get_db)]) -> dict[str, Any]:
    """The assistant stops using the query. The saved query stays."""
    s = db.get(SavedQuery, saved_id)
    if s is None:
        raise HTTPException(404, "Not found")
    _unchecked(s)
    db.commit()
    audit("sql.saved.uncheck", "allowed", p.username, f"saved query {s.id}", s.name)
    return _saved(s)


@router.delete("/saved/{saved_id}", status_code=204)
def delete_saved(saved_id: str, p: Analyst, db: Annotated[Session, Depends(get_db)]) -> Response:
    s = db.get(SavedQuery, saved_id)
    if s is None:
        raise HTTPException(404, "Not found")
    if s.created_by != p.username and not p.has_role("admin"):
        raise HTTPException(403, "Only the owner or an admin can delete a saved query")
    db.delete(s)
    db.commit()
    return Response(status_code=204)


class ExportIn(BaseModel):
    sql: str = Field(min_length=1, max_length=100_000)
    format: Literal["csv", "parquet"] = "csv"
    environment: str = Field("prod", min_length=1, max_length=16)


@router.post("/export")
async def export(body: ExportIn, p: Analyst) -> Response:
    env = _environment(body.environment)
    try:
        tbl = await run_in_threadpool(
            query_service().export_arrow, body.sql, access_for(p), get_settings().export_max_rows, env, p
        )
    except SqlRejected as e:
        raise HTTPException(400, str(e)) from None
    except duckdb.Error as e:
        raise HTTPException(400, str(e)[:2000]) from None
    buf = io.BytesIO()
    if body.format == "csv":
        pacsv.write_csv(tbl, buf)
        media = "text/csv"
    else:
        pq.write_table(tbl, buf, compression="zstd")
        media = "application/vnd.apache.parquet"
    audit("sql.export", "allowed", p.username, body.sql[:500], f"{tbl.num_rows} rows as {body.format}")
    return Response(
        buf.getvalue(),
        media_type=media,
        headers={"Content-Disposition": f'attachment; filename="query-result.{body.format}"'},
    )


@router.get("/schema")
def schema(p: Analyst, environment: str = Query("prod", max_length=16)) -> dict[str, Any]:
    cat = principal_catalog(p, _environment(environment))
    names = [t for ns in cat.list_namespaces() for t in visible_tables(cat, ".".join(ns))]

    def describe(name: tuple[str, ...]) -> dict[str, Any] | None:
        try:
            tbl = cat.load_table(name)
        except Exception:  # noqa: BLE001 — skip unreadable tables in autocomplete
            return None
        if environment == "prod":
            remember_columns(".".join(name[:-1]), name[-1], tbl)
        columns = [{"name": f.name, "type": str(f.field_type)} for f in tbl.schema().fields]
        return {"namespace": ".".join(name[:-1]), "table": name[-1], "columns": columns}

    with ThreadPoolExecutor(8) as pool:  # one at a time, a few hundred tables take seconds
        tables = [t for t in pool.map(describe, names) if t]
    return {"catalog": CATALOG_ALIAS, "environment": environment, "tables": tables}
