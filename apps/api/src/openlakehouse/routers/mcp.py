"""Model Context Protocol server (ADR-0025): read-only lakehouse tools for AI assistants.

Transport: MCP Streamable HTTP at ``POST /api/mcp``, answered with ``application/json`` (no server-initiated
SSE streams; ``GET`` returns 405 as the specification allows). Stateless: no ``Mcp-Session-Id`` is issued.

Security model:
* every request carries a platform bearer token (an API token from a service account, ADR-0024, or a session
  token); the caller's role decides which tools are listed and callable;
* every tool is read-only, and the catalog is always opened with the *reader* principal, even for engineers
  and admins, so a write cannot happen through this endpoint whatever the SQL guard decides;
* every tool call is written to the audit log (``mcp.tool``); SQL also lands in the query history;
* resources (catalog metadata by ``olh://`` URI) and prompts (ready-made exploration tasks) are thin views over the
  same tools: a resource read is a tool call with the same role check and audit entry;
* requests from browser pages are refused unless their origin is allow-listed (DNS-rebinding protection).
"""

from __future__ import annotations

import base64
import binascii
import json
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from typing import Any

import duckdb
from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import ValidationError
from sqlalchemy import select

from .. import (
    __version__,
    ai_columns,
    ask_model,
    checked,
    joins,
    load_files,
    loadable,
    metric_changes,
    metric_defs,
    metric_forecast,
    metric_goals,
    metric_review,
    oauth,
    repeats,
    series_forecast,
)
from ..config import PROD, get_settings
from ..db import MetricDef, QueryHistory, RunLog, session_scope
from ..drafts import WIDGETS_SCHEMA
from ..lakehouse.query import SqlRejected, query_service
from ..security import Principal, audit, current_principal
from . import catalog as catalog_routes
from . import files as file_routes
from . import pipelines as pipeline_routes

log = logging.getLogger(__name__)

router = APIRouter(tags=["mcp"])

# Revision 2026-07-28 is stateless: every request names its version in ``params._meta`` and there is no
# ``initialize`` handshake. Older clients still negotiate one of the legacy versions with ``initialize``, on the same
# endpoint (a dual-era server, ADR-0053).
MODERN_VERSIONS = ("2026-07-28",)
LEGACY_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26")
SUPPORTED_VERSIONS = MODERN_VERSIONS + LEGACY_VERSIONS
LATEST_VERSION = LEGACY_VERSIONS[0]  # what ``initialize`` proposes: modern clients never send it
SERVER_INFO = {"name": "openlakehouse", "title": "OpenLakehouse", "version": __version__}
INSTRUCTIONS = (
    "OpenLakehouse is an open-source lakehouse of Apache Iceberg tables organised in medallion layers: "
    "namespaces prefixed brz_ (Bronze, raw), slv_ (Silver, cleaned) and gld_ (Gold, curated). "
    "Start with list_namespaces / list_tables / describe_table, then query with run_sql (DuckDB dialect). "
    "Reference tables as lakehouse.<namespace>.<table>. All tools are read-only. Catalog metadata is also "
    "available as olh:// resources, and the explore_table and answer_with_sql prompts start common tasks. "
    "To work on the SQL models, dashboards and notebooks of a project as text files, start with get_project_files."
)

# JSON-RPC error codes
PARSE_ERROR, INVALID_REQUEST, METHOD_NOT_FOUND, INVALID_PARAMS = -32700, -32600, -32601, -32602
HEADER_MISMATCH, UNSUPPORTED_PROTOCOL_VERSION = -32020, -32022

# Request and result ``_meta`` keys of revision 2026-07-28
META_VERSION = "io.modelcontextprotocol/protocolVersion"
META_CLIENT_CAPABILITIES = "io.modelcontextprotocol/clientCapabilities"
META_CLIENT_INFO = "io.modelcontextprotocol/clientInfo"
META_SERVER_INFO = "io.modelcontextprotocol/serverInfo"
# How long a client may cache a result. Everything is computed for the signed-in user (tools by role, catalog by
# grants), so no result may be shared between users.
CACHE_SCOPE = "private"
TTL_MS = {
    "server/discover": 300_000,
    "tools/list": 60_000,
    "prompts/list": 60_000,
    "resources/list": 60_000,
    "resources/templates/list": 300_000,
    "resources/read": 0,  # live catalog data
}

_IDENT = {"type": "string", "pattern": "^[a-z][a-z0-9_]{0,62}$"}
_READ_ONLY = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}
# Write tools only file a request that the user approves in the workspace (ADR-0052): they change nothing by
# themselves, but approval does, so they are not marked read-only.
_REQUEST = {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False}


@dataclass(frozen=True)
class Tool:
    name: str
    title: str
    description: str
    min_role: str
    input_schema: dict[str, Any]
    fn: Callable[[Principal, dict[str, Any]], Any]
    write: bool = False  # an approval-request tool (ADR-0052); offered only when enabled, to OAuth-connected people

    def spec(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "title": self.title,
            "description": self.description,
            "inputSchema": self.input_schema,
            "annotations": {"title": self.title, **(_REQUEST if self.write else _READ_ONLY)},
        }


def _obj(props: dict[str, Any] | None = None, required: list[str] | None = None) -> dict[str, Any]:
    schema: dict[str, Any] = {"type": "object", "properties": props or {}, "additionalProperties": False}
    if required:
        schema["required"] = required
    return schema


def reader(p: Principal) -> Principal:
    """The principal the catalog sees for MCP calls: never above analyst, so it always gets the reader catalog."""
    return replace(p, role="analyst" if p.has_role("engineer") else p.role, scope="mcp", shares=False)


def _dump(v: Any) -> Any:
    if hasattr(v, "model_dump"):
        return v.model_dump(mode="json")
    if isinstance(v, list):
        return [_dump(x) for x in v]
    return v


# ---- tools ------------------------------------------------------------------------------------------------------


def _list_namespaces(p: Principal, a: dict[str, Any]) -> Any:
    return {"namespaces": _dump(catalog_routes.list_namespaces(reader(p), PROD))}


def _list_tables(p: Principal, a: dict[str, Any]) -> Any:
    return {"tables": catalog_routes.list_tables(a["namespace"], reader(p), PROD)}


def _describe_table(p: Principal, a: dict[str, Any]) -> Any:
    table = catalog_routes.get_table(a["namespace"], a["table"], reader(p), PROD)
    try:
        found = catalog_routes.joins_of(reader(p), PROD, f"{a['namespace']}.{a['table']}")
    except Exception:  # a hint is not worth a failed answer
        log.warning("could not look for joins", exc_info=True)
        found = []
    near = joins.places([c["name"] for c in table["schema"]])
    # First, because a long answer is cut.
    return ({"joins": found} if found else {}) | ({"places": near} if near else {}) | table


def not_loaded(query: str) -> dict[str, Any]:
    """Pipelines that would load what a search is about, when nobody has run them yet (ADR-0124)."""
    try:
        found = loadable.fitting(query)
    except Exception:  # a hint is not worth a failed search
        log.warning("could not look for data that is not loaded", exc_info=True)
        return {}
    return {"not_loaded_yet": found} if found else {}


def _search(p: Principal, a: dict[str, Any]) -> Any:
    q = str(a["query"]).strip()
    if not 1 <= len(q) <= 100:
        raise ValueError("query must be 1-100 characters")
    hits = catalog_routes.search(reader(p), PROD, q)
    return {"hits": hits} | ({} if hits else _on_this(p, q)) | not_loaded(q)


def _on_this(p: Principal, q: str) -> dict[str, Any]:
    """No name has the text in it, but a table may be about it. A model that hears only "nothing" says so (ADR-0242)."""
    if len(q) < 2:
        return {}
    try:
        found = catalog_routes.semantic_search(reader(p), PROD, q, 3)
    except Exception:  # the search by name has its answer already
        log.warning("could not look for tables on a topic", exc_info=True)
        return {}
    return {"tables_on_this": found} if found else {}


def _table_quality(p: Principal, a: dict[str, Any]) -> Any:
    with session_scope() as db:
        rows = catalog_routes.quality(a["namespace"], a["table"], reader(p), PROD, db, int(a.get("limit", 20)))
    return {"results": json.loads(json.dumps(rows, default=str))}


def _list_quality_issues(p: Principal, a: dict[str, Any]) -> Any:
    with session_scope() as db:
        rows = catalog_routes.quality_issues(reader(p), PROD, db, int(a.get("days", 30)))
    return {"issues": json.loads(json.dumps(rows, default=str))}


def _list_failing_pipelines(p: Principal, a: dict[str, Any]) -> Any:
    with session_scope() as db:
        return {"pipelines": _dump(pipeline_routes.failing_pipelines(reader(p), db, int(a.get("days", 30))))}


def _whats_new(p: Principal, a: dict[str, Any]) -> Any:
    with session_scope() as db:
        found = pipeline_routes.whats_new(p, db, str(a.get("topic") or "")[:200], int(a.get("limit", 8)))
    return {"news": [{"summary": n["summary"], "table": n["table"], "unusual": n["score"] >= 0.5} for n in found]}


def _table_lineage(p: Principal, a: dict[str, Any]) -> Any:
    with session_scope() as db:
        return _dump(catalog_routes.table_lineage(a["namespace"], a["table"], reader(p), PROD, db))


def _table_usage(p: Principal, a: dict[str, Any]) -> Any:
    with session_scope() as db:
        return catalog_routes.table_usage(a["namespace"], a["table"], reader(p), db, a.get("column"))


def _column_lineage(p: Principal, a: dict[str, Any]) -> Any:
    with session_scope() as db:
        return catalog_routes.column_lineage(a["namespace"], a["table"], reader(p), db, a["column"])


def _list_files(p: Principal, a: dict[str, Any]) -> Any:
    files = file_routes.list_landing(reader(p))
    return _dump(load_files.listed(files, str(a.get("contains") or ""), int(a.get("limit", 50))))


def _list_pipelines(p: Principal, a: dict[str, Any]) -> Any:
    with session_scope() as db:
        out = pipeline_routes.list_pipelines(reader(p), db)
    return {"pipelines": json.loads(json.dumps(_dump(out), default=str))}


def _list_runs(p: Principal, a: dict[str, Any]) -> Any:
    with session_scope() as db:
        out = pipeline_routes.list_runs(reader(p), db, a.get("pipeline"), int(a.get("limit", 20)))
    return {"runs": _dump(out)}


def _names(p: Principal, ns: str, table: str) -> list[dict[str, Any]]:
    return [{"name": c} for c in catalog_routes.column_names(reader(p), PROD, f"{ns}.{table}")]


def _few(p: Principal, sql: str) -> list[list[Any]]:
    """The rows of a small question to the tables, asked as the user. It is no query of theirs, so no history has it."""
    return [list(row) for row in query_service().execute(sql, "read", 5, principal=p).rows]


def join_note(p: Principal, sql: str) -> str:
    """What is wrong with the joins of a query: columns with different codes, as far as the pipelines and metrics say
    how tables join (ADR-0134), the rows of every year at once (ADR-0139), or a sum that
    counts a row many times (ADR-0231)."""
    try:
        found = joins.doubtful(sql)
        if found and catalog_routes.seen_by(reader(p), PROD, found.tables) == found.tables:
            return joins.note(found)
        if mixed := joins.mixed_periods(sql, lambda t: catalog_routes.column_names(reader(p), PROD, t)):
            return joins.mixed_note(mixed)
        return repeats.multiplied(sql, lambda ns, t: _names(p, ns, t), lambda q: _few(p, q))
    except Exception:  # a hint is not worth a failed query
        log.warning("could not check the joins of a query", exc_info=True)
    return ""


def _run_sql(p: Principal, a: dict[str, Any]) -> Any:
    sql = str(a["sql"])
    limit = int(a.get("limit", 200))
    with session_scope() as db:
        hist = QueryHistory(sql=sql, engine="duckdb", username=p.username, status="running")
        db.add(hist)
        db.commit()
        qid = hist.id
    status, err, res = "failed", None, None
    try:
        # Always the read-only catalog and the read-only SQL guard, whatever the caller's role.
        res = query_service().execute(sql, "read", limit, qid, principal=p)
        status = "succeeded"
    except SqlRejected as e:
        err = str(e)
        audit("mcp.sql", "denied", p.username, sql[:500], err)
        raise ValueError(f"Statement rejected: {err}. MCP is read-only: only queries are allowed.") from None
    except TimeoutError as e:
        status, err = "cancelled", str(e)
        raise ValueError(err) from None
    except duckdb.Error as e:
        err = str(e).split("\n\nLINE")[0][:2000]
        raise ValueError(err) from None
    finally:
        with session_scope() as db:
            h = db.get(QueryHistory, qid)
            if h is not None:
                h.status, h.error = status, err
                if res is not None:
                    h.row_count, h.elapsed_ms = res.row_count, res.elapsed_ms
                db.commit()
    return {
        "columns": res.columns,
        "rows": res.rows,
        "row_count": res.row_count,
        "truncated": res.truncated,
        "elapsed_ms": res.elapsed_ms,
    } | ({"note": wrong} if (wrong := join_note(p, sql)) else {})


def query_metric(p: Principal, name: str, q: metric_defs.MetricQuery) -> dict[str, Any]:
    with session_scope() as db:
        row = metric_defs.by_name(db, name)
        m = metric_defs.definition(row)
    sql = metric_defs.compile_query(m, q)
    return {"metric": m.name, "unit": m.unit, "description": m.description, "sql": sql} | _run_sql(
        p, {"sql": sql, "limit": q.limit}
    )


def metric_question(a: dict[str, Any]) -> metric_defs.MetricQuery:
    """The question in a query_metric call. ValueError when it does not fit."""
    try:
        return metric_defs.MetricQuery.model_validate({"limit": 200, **{k: v for k, v in a.items() if k != "metric"}})
    except ValidationError as e:
        first = e.errors()[0]
        raise ValueError(f"{'.'.join(str(x) for x in first['loc'])}: {first['msg']}") from None


METRIC_FILTERS = {
    "type": "array",
    "maxItems": 20,
    "items": {
        "type": "object",
        "properties": {
            "column": {"type": "string"},
            "op": {"type": "string", "enum": [*metric_defs.COMPARE, "in"]},
            "value": {},
        },
        "required": ["column", "value"],
    },
}


def _query_metric(p: Principal, a: dict[str, Any]) -> Any:
    return query_metric(p, a["metric"], metric_question(a))


def explain_metric(p: Principal, name: str, q: metric_changes.ChangeQuery, today: date | None = None) -> dict[str, Any]:
    with session_scope() as db:
        m = metric_defs.definition(metric_defs.by_name(db, name))
    day = today or datetime.now(UTC).date()
    return metric_changes.explain(m, q, day, lambda sql: _run_sql(p, {"sql": sql})["rows"])


def change_question(a: dict[str, Any]) -> metric_changes.ChangeQuery:
    """The question in an explain_metric_change call. ValueError when it does not fit."""
    try:
        return metric_changes.ChangeQuery.model_validate({k: v for k, v in a.items() if k != "metric"})
    except ValidationError as e:
        first = e.errors()[0]
        raise ValueError(f"{'.'.join(str(x) for x in first['loc'])}: {first['msg']}") from None


def _explain_metric(p: Principal, a: dict[str, Any]) -> Any:
    return explain_metric(p, a["metric"], change_question(a))


def forecast_metric(p: Principal, name: str, q: metric_forecast.ForecastQuery) -> dict[str, Any]:
    with session_scope() as db:
        m = metric_defs.definition(metric_defs.by_name(db, name))
    return metric_forecast.forecast(p, m, q, datetime.now(UTC).date())


def metric_goal(p: Principal, name: str) -> dict[str, Any]:
    with session_scope() as db:
        m = metric_defs.definition(metric_defs.by_name(db, name))
    return metric_goals.progress(p, m, datetime.now(UTC).date())


def forecast_question(a: dict[str, Any]) -> metric_forecast.ForecastQuery:
    """The question in a forecast_metric call. ValueError when it does not fit."""
    try:
        return metric_forecast.ForecastQuery.model_validate({k: v for k, v in a.items() if k != "metric"})
    except ValidationError as e:
        first = e.errors()[0]
        raise ValueError(f"{'.'.join(str(x) for x in first['loc'])}: {first['msg']}") from None


def _forecast_metric(p: Principal, a: dict[str, Any]) -> Any:
    out = forecast_metric(p, a["metric"], forecast_question(a))
    return out | {"history": out["history"][-5:]}  # the summary says from how many


def forecast_series(p: Principal, a: dict[str, Any], today: date | None = None) -> dict[str, Any]:
    out = _run_sql(p, {"sql": a["sql"], "limit": series_forecast.MAX_POINTS})
    if out["truncated"]:
        raise ValueError(f"the query gives more than {series_forecast.MAX_POINTS} rows. Select one series")
    names = [c["name"] for c in out["columns"]]
    return series_forecast.forecast(names, out["rows"], a.get("periods"), today or datetime.now(UTC).date())


def _forecast_series(p: Principal, a: dict[str, Any]) -> Any:
    out = forecast_series(p, a)
    return out | {"history": out["history"][-5:]}  # the summary says from how many


def _list_trained_models(p: Principal, a: dict[str, Any]) -> Any:
    try:
        return {"models": [ask_model.overview(t) for t in ask_model.every()]}
    except HTTPException as e:
        raise ValueError(str(e.detail)) from None


def _ask_model(p: Principal, a: dict[str, Any]) -> Any:
    try:
        t = ask_model.one(str(a["model"]), a.get("version"))
    except LookupError as e:
        raise ValueError(str(e)) from None
    out = ask_model.ask(t, dict(a["case"]), ask_model.reader(p), ask_model.predictor(t))
    audit("ml.ask", "allowed", p.username, f"model {t.name}", f"v{t.version} from {len(out['effects'])} input(s)")
    return {k: out[k] for k in ("summary", "answer", "usual", "effects", "not_given", "notes")}


def _find_checked_queries(p: Principal, a: dict[str, Any]) -> Any:
    known = checked.everything()
    found = checked.close_to(a["question"], known, 10) if a.get("question") else known[:50]
    return {"queries": [{"question": c.question, "sql": c.sql, "checked_by": c.checked_by} for c in found]}


def review_metrics(p: Principal, period: metric_review.Period = "week") -> dict[str, Any]:
    with session_scope() as db:
        found = [metric_defs.definition(r) for r in db.scalars(select(MetricDef).order_by(MetricDef.name))]
    return metric_review.review(p, found, period, datetime.now(UTC).date())


def _review_metrics(p: Principal, a: dict[str, Any]) -> Any:
    return review_metrics(p, a.get("period") or "week")


def _list_metrics(p: Principal, a: dict[str, Any]) -> Any:
    with session_scope() as db:
        rows = db.scalars(select(MetricDef).order_by(MetricDef.name)).all()
        return {"metrics": [metric_defs.for_model(metric_defs.definition(r)) for r in rows]}


def _preview_table(p: Principal, a: dict[str, Any]) -> Any:
    ns, table = a["namespace"], a["table"]
    catalog_routes._ident(ns, table)
    return _run_sql(p, {"sql": f"SELECT * FROM lakehouse.{ns}.{table} LIMIT {int(a.get('limit', 20))}", "limit": 100})


def _search_rows(p: Principal, a: dict[str, Any]) -> Any:
    ns, table = a["namespace"], a["table"]
    catalog_routes._ident(ns, table)
    out = catalog_routes.search_rows(ns, table, reader(p), PROD, str(a["query"]), int(a.get("limit", 5)))
    return json.loads(json.dumps(ai_columns.for_model(out), default=str))


def _find_tables(p: Principal, a: dict[str, Any]) -> Any:
    """Tables ranked by meaning (ADR-0049), or by words when no embedding model answers (ADR-0229)."""
    q = str(a["query"])
    return {"tables": catalog_routes.semantic_search(reader(p), PROD, q, int(a.get("limit", 10)))} | not_loaded(q)


def _profile_table(p: Principal, a: dict[str, Any]) -> Any:
    """Column statistics (nulls, distinct count, min, max, mean) computed with DuckDB SUMMARIZE as the reader."""
    return json.loads(json.dumps(catalog_routes.profile(a["namespace"], a["table"], reader(p), PROD), default=str))


LOG_LINE_CHARS = 500


def _get_run(p: Principal, a: dict[str, Any]) -> Any:
    """A run with its steps and error, plus its last log lines (newest last), for explaining what happened."""
    tail = int(a.get("log_lines", 40))
    with session_scope() as db:
        run = _dump(pipeline_routes.get_run(str(a["run_id"]), reader(p), db))
        rows = db.scalars(
            select(RunLog).where(RunLog.run_id == run["id"]).order_by(RunLog.seq.desc()).limit(tail)
        ).all()
    logs = [
        {"seq": r.seq, "level": r.level, "step": r.step, "message": (r.message or "")[:LOG_LINE_CHARS]}
        for r in reversed(rows)
    ]
    return {"run": run, "logs": logs}


def _models_to_build(row: Any) -> dict[str, Any] | None:
    """The run that builds the models an approved request changed, and what depends on them (ADR-0092)."""
    if row.status != "approved":
        return None
    if row.kind == "project_files":
        project, models = row.result["project"], row.result.get("models") or []
    elif row.kind in ("sql_model", "model_edit"):
        project, models = row.payload["project"], [row.payload["name"]]
    else:
        return None
    select = " ".join(f"+{m}" for m in models)
    return {"pipeline": "sql_models", "params": {"project": project, "select": select}} if models else None


def _request_view(row: Any) -> dict[str, Any]:
    from .. import actions

    out = json.loads(json.dumps(actions.view(row), default=str))
    if row.kind == "project_files":  # the agent has the text of its files
        out["payload"] = {
            **{k: v for k, v in out["payload"].items() if k != "base"},
            "files": sorted(row.payload["files"]),
        }
    built = _models_to_build(row)
    if built:
        out["next"] = {
            "note": "The tables are not built yet, unless the user did it: see list_runs, or request this run",
            **built,
        }
    out["approve_in"] = "the OpenLakehouse workspace, Assistant page (Requests from connected apps)"
    return out


def _request_pipeline_run(p: Principal, a: dict[str, Any]) -> Any:
    from .. import actions

    payload = actions.check_pipeline_run(str(a["pipeline"]), dict(a.get("params") or {}))
    with session_scope() as db:
        row = actions.create(p, "pipeline_run", payload, str(a["reason"]), db)
        if actions.auto_approve(row, p, db):
            audit(
                "action.auto_approve",
                row.status,
                p.username,
                f"{row.kind} {row.id}",
                f"from {row.client}: {row.result}"[:500],
            )
        return _request_view(row)


def _request_table_docs(p: Principal, a: dict[str, Any]) -> Any:
    from .. import actions

    payload = actions.check_table_docs(p, a["namespace"], a["table"], a.get("comment"), dict(a.get("columns") or {}))
    with session_scope() as db:
        row = actions.create(p, "table_docs", payload, str(a["reason"]), db)
        return _request_view(row)


def _request_column_changes(p: Principal, a: dict[str, Any]) -> Any:
    from .. import actions

    with session_scope() as db:
        payload = actions.check_table_columns(p, a["namespace"], a["table"], a["changes"], db)
        row = actions.create(p, "table_columns", payload, str(a["reason"]), db)
        return _request_view(row)


def _request_metric(p: Principal, a: dict[str, Any]) -> Any:
    from .. import actions

    with session_scope() as db:
        payload = actions.check_metric(p, {k: v for k, v in a.items() if k != "reason"}, db)
        return _request_view(actions.create(p, "metric", payload, str(a["reason"]), db))


def _request_schedule(p: Principal, a: dict[str, Any]) -> Any:
    from .. import actions

    with session_scope() as db:
        payload = actions.check_schedule(
            a["name"], a["pipeline"], a["cron"], a.get("timezone") or "UTC", dict(a.get("params") or {}), db
        )
        row = actions.create(p, "schedule", payload, str(a["reason"]), db)
        return _request_view(row)


def _request_model_tests(p: Principal, a: dict[str, Any]) -> Any:
    from .. import actions

    with session_scope() as db:
        payload = actions.check_model_tests(a["project"], a["model"], list(a["tests"]), db)
        row = actions.create(p, "model_tests", payload, str(a["reason"]), db)
        return _request_view(row)


def _request_sql_model(p: Principal, a: dict[str, Any]) -> Any:
    from .. import actions, drafts

    payload = drafts.check_model(p, a)
    with session_scope() as db:
        return _request_view(actions.create(p, "sql_model", payload, str(a["reason"]), db))


def _request_model_edit(p: Principal, a: dict[str, Any]) -> Any:
    from .. import actions, drafts

    payload = drafts.check_model_edit(p, a)
    del payload["summary"]  # the request has a reason
    with session_scope() as db:
        return _request_view(actions.create(p, "model_edit", payload, str(a["reason"]), db))


def _request_dashboard(p: Principal, a: dict[str, Any]) -> Any:
    from .. import actions, drafts

    payload = drafts.check_dashboard(p, a)
    with session_scope() as db:
        return _request_view(actions.create(p, "dashboard", payload, str(a["reason"]), db))


def _get_project_files(p: Principal, a: dict[str, Any]) -> Any:
    from .. import project_changes
    from . import project_files as routes

    with session_scope() as db:
        got = routes.project_files(str(a["project"]), p, db)
    return {"project": got["project"], **project_changes.select(got["files"], list(a.get("paths") or []))}


def _request_project_changes(p: Principal, a: dict[str, Any]) -> Any:
    from .. import actions, project_changes

    with session_scope() as db:
        payload = project_changes.check(p, str(a["project"]), dict(a["files"]), db)
        return _request_view(actions.create(p, "project_files", payload, str(a["reason"]), db))


MODEL_SQL_CHARS = 4000


def _list_models(p: Principal, a: dict[str, Any]) -> Any:
    from .. import suggest_tests
    from ..db import Project, SqlModel

    with session_scope() as db:
        q = select(SqlModel, Project.name).join(Project, Project.id == SqlModel.project_id)
        if a.get("project"):
            q = q.where(Project.name == a["project"])
        if a.get("model"):
            q = q.where(SqlModel.name == a["model"])
        rows = db.execute(q.order_by(Project.name, SqlModel.name).limit(200)).all()
        projects = db.scalars(select(Project.name).order_by(Project.name).limit(200)).all()
        return {
            "projects": list(projects),
            "models": [
                {
                    "project": proj,
                    "model": m.name,
                    "table": f"{m.namespace}.{m.name}",
                    "description": m.description,
                    "output_columns": suggest_tests.output_columns(m.sql),
                    "tests": m.tests or [],
                    "materialization": m.materialization or "table",
                    "unique_key": m.unique_key or [],
                    "sql": m.sql[:MODEL_SQL_CHARS],
                    "sql_truncated": len(m.sql) > MODEL_SQL_CHARS,
                }
                for m, proj in rows
            ],
        }


def _model_history(p: Principal, a: dict[str, Any]) -> Any:
    from . import models

    with session_scope() as db:
        rows = models.model_versions(a["project"], a["model"], p, db)
    keep = ("action", "changed_by", "changed_at", "changes")
    return {
        "project": a["project"],
        "model": a["model"],
        "versions": [
            {**{k: r[k] for k in keep}, "sql_before": r["content"]["sql"][:MODEL_SQL_CHARS]}
            for r in json.loads(json.dumps(rows[:10], default=str))
        ],
    }


def _list_dashboards(p: Principal, a: dict[str, Any]) -> Any:
    from . import dashboards as dashboard_routes

    with session_scope() as db:
        rows = dashboard_routes.list_dashboards(p, db, a.get("project"))[:200]
    keys = ("id", "name", "project", "description", "widget_count", "created_by", "can_edit")
    return {"dashboards": [{k: d[k] for k in keys} for d in rows]}


def _get_dashboard(p: Principal, a: dict[str, Any]) -> Any:
    from . import dashboards as dashboard_routes

    with session_scope() as db:
        d = dashboard_routes.get_dashboard(str(a["dashboard_id"]), p, db)
    keys = ("id", "name", "project", "description", "parameters", "can_edit")
    widget_keys = ("id", "title", "sql", "metric", "saved_query_name", "engine", "chart", "position")
    return {
        **{k: d[k] for k in keys},
        "widgets": [
            {**{k: w[k] for k in widget_keys}, "updated_at": w["updated_at"].isoformat()} for w in d["widgets"]
        ],
    }


def _get_request(p: Principal, a: dict[str, Any]) -> Any:
    from .. import actions

    with session_scope() as db:
        try:
            return _request_view(actions.get_own(str(a["request_id"]), p.id, db))
        except LookupError:
            raise ValueError("no such request") from None


_REASON = {"type": "string", "minLength": 1, "maxLength": 1000, "description": "Why, shown to the user"}

WRITE_TOOLS: tuple[Tool, ...] = (
    Tool(
        "request_pipeline_run",
        "Request a pipeline run",
        "Ask the user to start a pipeline run. The request waits until the user approves it in the workspace, unless "
        "the user chose to always allow this exact run from this app: then it starts at once (status approved, with "
        "the run id). Returns the request; check it later with get_request.",
        "engineer",
        _obj(
            {
                "pipeline": {"type": "string", "minLength": 1, "maxLength": 128},
                "params": {"type": "object"},
                "reason": _REASON,
            },
            ["pipeline", "reason"],
        ),
        _request_pipeline_run,
        write=True,
    ),
    Tool(
        "request_table_docs",
        "Request table documentation changes",
        "Ask the user to set a table's description and/or column descriptions. Nothing changes now: the request "
        "waits until the user approves it in the workspace.",
        "engineer",
        _obj(
            {
                "namespace": _IDENT,
                "table": _IDENT,
                "comment": {"type": "string", "maxLength": 1000},
                "columns": {"type": "object", "additionalProperties": {"type": "string", "maxLength": 500}},
                "reason": _REASON,
            },
            ["namespace", "table", "reason"],
        ),
        _request_table_docs,
        write=True,
    ),
    Tool(
        "request_column_changes",
        "Request changes to the columns of a table",
        "Ask the user to add, rename, widen or drop columns of a table that no SQL model builds (for those, change the "
        "model). Each change is an object: {op: add, name, type, doc?} | {op: rename, name, to} | {op: widen, name, "
        "type} (int to long, float to double, decimal with more digits) | {op: drop, name}. One change per column. No "
        "data is rewritten. The answer lists what reads and writes these columns; nothing changes until the user "
        "approves.",
        "engineer",
        _obj(
            {
                "namespace": _IDENT,
                "table": _IDENT,
                "changes": {"type": "array", "minItems": 1, "maxItems": 100, "items": {"type": "object"}},
                "reason": _REASON,
            },
            ["namespace", "table", "changes", "reason"],
        ),
        _request_column_changes,
        write=True,
    ),
    Tool(
        "request_metric",
        "Request a metric",
        "Ask the user to define a metric, or to change the one with this name: an aggregate over a table that people "
        "and agents then ask for with query_metric. Call list_metrics first. For a change, give only what changes. The "
        "definition is checked against the table; nothing is saved until the user approves.",
        "engineer",
        _obj(
            {
                "name": {"type": "string", "minLength": 1, "maxLength": 63, "description": "e.g. net_revenue"},
                "description": {"type": "string", "maxLength": 1000, "description": "Meaning, and its other names"},
                "table": {"type": "string", "maxLength": 130, "description": "namespace.table"},
                "expression": {"type": "string", "maxLength": 2000, "description": "Aggregate, e.g. sum(amount)"},
                "filter": {"type": "string", "maxLength": 2000, "description": "SQL condition for the rows that count"},
                "time_column": {"type": "string", "maxLength": 255},
                "dimensions": {
                    "type": "array",
                    "maxItems": 50,
                    "items": {"type": "string"},
                    "description": "Columns to split and filter by",
                },
                "lookups": {
                    "type": "array",
                    "maxItems": 5,
                    "description": "Only to split by a column of another table, which has one row per key",
                    "items": {
                        "type": "object",
                        "properties": {
                            "table": {"type": "string", "description": "The other table, namespace.table"},
                            "on": {"type": "string", "description": "Column of the metric's table that holds the key"},
                            "key": {
                                "type": "string",
                                "description": "Key column of the other table, if named otherwise",
                            },
                            "columns": {"type": "array", "minItems": 1, "items": {"type": "string"}},
                        },
                        "required": ["table", "on", "columns"],
                    },
                },
                "unit": {"type": "string", "maxLength": 32},
                "goal": {
                    "type": "object",
                    "description": "Only when the user names a target: what each period should reach",
                    "properties": {
                        "period": {"type": "string", "enum": ["week", "month", "quarter", "year"]},
                        "direction": {"type": "string", "enum": ["at_least", "at_most"]},
                        "value": {"type": "number"},
                    },
                    "required": ["period", "value"],
                },
                "reason": _REASON,
            },
            ["name", "reason"],
        ),
        _request_metric,
        write=True,
    ),
    Tool(
        "request_schedule",
        "Request a pipeline schedule",
        "Ask the user to schedule a pipeline on a cron expression (5 fields, e.g. '0 6 * * *'). Nothing is "
        "scheduled now: the request waits until the user approves it in the workspace.",
        "engineer",
        _obj(
            {
                "name": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": 128,
                    "pattern": "^[A-Za-z0-9][A-Za-z0-9 _.\\-]*$",
                },
                "pipeline": {"type": "string", "minLength": 1, "maxLength": 128},
                "cron": {"type": "string", "minLength": 1, "maxLength": 128},
                "timezone": {"type": "string", "maxLength": 64, "description": "IANA name, default UTC"},
                "params": {"type": "object"},
                "reason": _REASON,
            },
            ["name", "pipeline", "cron", "reason"],
        ),
        _request_schedule,
        write=True,
    ),
    Tool(
        "request_model_tests",
        "Request data tests for a SQL model",
        "Ask the user to add data tests to a SQL model (see list_models). Each test is an object: "
        "{type: not_null|unique|accepted_values|min_rows|expression, column?, values?, min_rows?, expression?, "
        "warn_only?}. Tests are checked now and added only when the user approves.",
        "engineer",
        _obj(
            {
                "project": {"type": "string", "minLength": 1, "maxLength": 128},
                "model": _IDENT,
                "tests": {"type": "array", "minItems": 1, "maxItems": 20, "items": {"type": "object"}},
                "reason": _REASON,
            },
            ["project", "model", "tests", "reason"],
        ),
        _request_model_tests,
        write=True,
    ),
    Tool(
        "request_sql_model",
        "Request a new SQL model",
        "Ask the user to create a SQL model: one SELECT that the project's build materialises as a table. Use "
        "list_models for projects and existing models, which the SQL references as {{ ref('name') }}. The draft is "
        "checked now and the model is created only when the user approves.",
        "engineer",
        _obj(
            {
                "project": {"type": "string", "minLength": 1, "maxLength": 128},
                "name": {"type": "string", "minLength": 1, "maxLength": 63},
                "sql": {"type": "string", "minLength": 1, "maxLength": 20_000},
                "description": {"type": "string", "maxLength": 1000},
                "reason": _REASON,
            },
            ["project", "name", "sql", "reason"],
        ),
        _request_sql_model,
        write=True,
    ),
    Tool(
        "request_model_edit",
        "Request a change to a SQL model",
        "Ask the user to replace the SQL of an existing SQL model, for example to fix a failed sql_models run. Read "
        "the model with list_models first and give the complete new SQL. It is checked now; the user sees the "
        "difference, and the model changes only when they approve.",
        "engineer",
        _obj(
            {
                "project": {"type": "string", "minLength": 1, "maxLength": 128},
                "name": {"type": "string", "minLength": 1, "maxLength": 63},
                "sql": {"type": "string", "minLength": 1, "maxLength": 20_000},
                "reason": _REASON,
            },
            ["project", "name", "sql", "reason"],
        ),
        _request_model_edit,
        write=True,
    ),
    Tool(
        "request_dashboard",
        "Request a new dashboard",
        "Ask the user to create a dashboard of 1 to 6 widgets, each a read-only DuckDB query and how to draw it. "
        "Every query is run once now to check it, and chart fields must be columns of its result. The dashboard is "
        "created only when the user approves.",
        "engineer",
        _obj(
            {
                "name": {"type": "string", "minLength": 1, "maxLength": 128},
                "description": {"type": "string", "maxLength": 1000},
                "widgets": WIDGETS_SCHEMA,
                "reason": _REASON,
            },
            ["name", "widgets", "reason"],
        ),
        _request_dashboard,
        write=True,
    ),
    Tool(
        "request_project_changes",
        "Request changes to the files of a project",
        "Ask the user to change or add SQL models, dashboards and notebooks of a project together. Read them with "
        "get_project_files first, and give the complete new text of only the files that change, by path. The files "
        "are checked now, but widget queries are not run: try them with run_sql. The user sees the differences, and "
        "either all of it is saved when they approve, or nothing. Nothing can be deleted or renamed, tables are not "
        "built and notebooks do not run.",
        "engineer",
        _obj(
            {
                "project": {"type": "string", "minLength": 1, "maxLength": 128},
                "files": {
                    "type": "object",
                    "additionalProperties": {"type": "string", "maxLength": 1_000_000},
                    "description": "New text by path, e.g. models/daily.sql",
                },
                "reason": _REASON,
            },
            ["project", "files", "reason"],
        ),
        _request_project_changes,
        write=True,
    ),
    Tool(
        "get_request",
        "Get a request's status",
        "Status of a request made with a request_* tool: pending, approved (with the result, e.g. a run id), "
        "rejected, failed or expired.",
        "viewer",
        _obj({"request_id": {"type": "string", "minLength": 1, "maxLength": 64}}, ["request_id"]),
        _get_request,
        write=True,
    ),
)

TOOLS: dict[str, Tool] = {
    t.name: t
    for t in (
        Tool(
            "list_namespaces",
            "List namespaces",
            "List the lakehouse namespaces (schemas) with their medallion layer (bronze, silver, gold, platform, "
            "sandbox) and properties.",
            "viewer",
            _obj(),
            _list_namespaces,
        ),
        Tool(
            "list_tables",
            "List tables",
            "List the Iceberg tables in one namespace.",
            "viewer",
            _obj({"namespace": _IDENT}, ["namespace"]),
            _list_tables,
        ),
        Tool(
            "describe_table",
            "Describe a table",
            "Schema (columns, types, docs), how to join it to other tables, partitioning, properties, current "
            "snapshot and snapshot history of a table.",
            "viewer",
            _obj({"namespace": _IDENT, "table": _IDENT}, ["namespace", "table"]),
            _describe_table,
        ),
        Tool(
            "search_catalog",
            "Search the catalog",
            "Find namespaces, tables and columns whose name (or column doc) contains the text. When none does, it "
            "names the tables that are about it.",
            "viewer",
            _obj({"query": {"type": "string", "minLength": 1, "maxLength": 100}}, ["query"]),
            _search,
        ),
        Tool(
            "table_quality",
            "Data quality results",
            "Latest data-quality check results recorded for a table (newest first).",
            "viewer",
            _obj(
                {"namespace": _IDENT, "table": _IDENT, "limit": {"type": "integer", "minimum": 1, "maximum": 200}},
                ["namespace", "table"],
            ),
            _table_quality,
        ),
        Tool(
            "list_quality_issues",
            "List data quality issues",
            "Checks whose latest result failed or warned, across all tables: observed and expected value, since when, "
            "and the pipeline run that recorded it. Empty when every check passes.",
            "viewer",
            _obj({"days": {"type": "integer", "minimum": 1, "maximum": 365, "description": "Default 30"}}),
            _list_quality_issues,
        ),
        Tool(
            "list_failing_pipelines",
            "List failing pipelines",
            "Pipelines whose latest finished run failed: the run, its error, since when, how many runs failed in a "
            "row, and an explanation if there is one. Empty when nothing is failing.",
            "viewer",
            _obj({"days": {"type": "integer", "minimum": 1, "maximum": 365, "description": "Default 30"}}),
            _list_failing_pipelines,
        ),
        Tool(
            "whats_new",
            "What is new in the data",
            "The newest values of the numbers that people follow in the loaded data, such as inflation, interest "
            "rates, prices and debt, compared with before and with all of their history. The most unusual come first. "
            "Start from the summaries. With a topic: only what is about it. A few chosen numbers, not all countries or "
            "companies: for a ranking, a comparison or a forecast, query the tables.",
            "analyst",
            _obj(
                {
                    "topic": {"type": "string", "maxLength": 200, "description": "Such as gold, or inflation in Japan"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 50, "description": "Default 8"},
                }
            ),
            _whats_new,
        ),
        Tool(
            "table_lineage",
            "Table lineage",
            "Upstream and downstream lineage graph of a table (sources, tables and the pipelines between them).",
            "viewer",
            _obj({"namespace": _IDENT, "table": _IDENT}, ["namespace", "table"]),
            _table_lineage,
        ),
        Tool(
            "table_usage",
            "What uses a table or column",
            "SQL models, dashboards, saved queries and pipelines that read a table, and the columns each one uses "
            "(null: all of them, or not known). Name a column to get only what would break without it.",
            "viewer",
            _obj(
                {"namespace": _IDENT, "table": _IDENT, "column": {"type": "string", "minLength": 1, "maxLength": 255}},
                ["namespace", "table"],
            ),
            _table_usage,
        ),
        Tool(
            "list_metrics",
            "List metrics",
            "Metrics that this workspace defined once, such as revenue: what each means, its table and SQL expression, "
            "and the dimensions it can be split and filtered by.",
            "viewer",
            _obj(),
            _list_metrics,
        ),
        Tool(
            "query_metric",
            "Get the values of a metric",
            "Values of a defined metric, by dimension and time step. Prefer it to your own SQL whenever a metric fits "
            "the question: the definition is the agreed one. The answer includes the SQL.",
            "analyst",
            _obj(
                {
                    "metric": {"type": "string", "minLength": 1, "maxLength": 63},
                    "by": {"type": "array", "maxItems": 5, "items": {"type": "string"}, "description": "Dimensions"},
                    "grain": {"type": "string", "enum": list(metric_defs.GRAINS), "description": "Time step"},
                    "since": {"type": "string", "description": "First day, YYYY-MM-DD"},
                    "until": {"type": "string", "description": "Day after the last, YYYY-MM-DD"},
                    "filters": METRIC_FILTERS,
                    "limit": {"type": "integer", "minimum": 1, "maximum": 1000},
                },
                ["metric"],
            ),
            _query_metric,
        ),
        Tool(
            "forecast_metric",
            "Forecast a metric",
            "What a defined metric will probably be in the coming days, weeks, months or quarters, from its own past, "
            "with a range and how far off such forecasts were. The current period comes first. Start from the summary.",
            "analyst",
            _obj(
                {
                    "metric": {"type": "string", "description": "Its name, from list_metrics"},
                    "period": {"type": "string", "enum": ["day", "week", "month", "quarter"]},
                    "periods": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 60,
                        "description": "How many, counted from the current one: 2 for next month",
                    },
                    "filters": METRIC_FILTERS,
                },
                ["metric", "period"],
            ),
            _forecast_metric,
        ),
        Tool(
            "forecast_series",
            "Forecast a series",
            "What the values of a query will probably be next, from their own past, with a range and how far off such "
            "forecasts were. For any table with dates. The query gives two columns, the date first and the value "
            "second, one row for each date, all of the past. Start from the summary.",
            "analyst",
            _obj(
                {
                    "sql": {
                        "type": "string",
                        "minLength": 1,
                        "maxLength": 20000,
                        "description": "SELECT date, value FROM lakehouse.<namespace>.<table> WHERE one series",
                    },
                    "periods": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": series_forecast.MAX_AHEAD,
                        "description": "How many values after the newest one, such as 6 for six months",
                    },
                },
                ["sql"],
            ),
            _forecast_series,
        ),
        Tool(
            "list_trained_models",
            "List trained models",
            "Machine learning models that were trained here: what each one predicts, for which table, the inputs it "
            "reads, how good it was on rows it had not seen, and what the last check on newer rows found.",
            "viewer",
            _obj(),
            _list_trained_models,
        ),
        Tool(
            "ask_model",
            "Ask a trained model",
            "What a trained model says about one case, such as how likely one loan is to fail. Give what is known in "
            "case, by the names of the model's inputs (list_trained_models); leave out what is not known: it is "
            "averaged over real rows. The summary says the answer, what is usual, how much each input changed it, "
            "and how good the model is.",
            "analyst",
            _obj(
                {
                    "model": {"type": "string", "minLength": 1, "maxLength": 128},
                    "case": {
                        "type": "object",
                        "description": "Input name to value, such as {amount_usd: 50000, state_code: TX}",
                    },
                    "version": {"type": "integer", "minimum": 1, "description": "Only if the user asks for one"},
                },
                ["model", "case"],
            ),
            _ask_model,
        ),
        Tool(
            "find_checked_queries",
            "Find checked queries",
            "Queries that an engineer confirmed as the right way to answer a question. Look here before you write SQL "
            "about the data. If one answers the same question, run it as it is. If the user wants another period, "
            "group or filter, change only that. Without a question: all of them.",
            "analyst",
            _obj({"question": {"type": "string", "maxLength": 1000, "description": "What the user asked"}}),
            _find_checked_queries,
        ),
        Tool(
            "review_metrics",
            "Review all metrics",
            "How every defined metric did in the last complete day, week, month or quarter: its value, its change, and "
            "whether that is unusual for its own history. Also whether goals for the current period will be reached. "
            "Unusual ones come first. Start from the summary.",
            "analyst",
            _obj(
                {
                    "period": {
                        "type": "string",
                        "enum": ["day", "week", "month", "quarter"],
                        "description": "Default week",
                    }
                }
            ),
            _review_metrics,
        ),
        Tool(
            "explain_metric_change",
            "Find out why a metric changed",
            "Compares a period of a defined metric with the one before or a year earlier, and finds the groups in its "
            "dimensions that made the difference. Without dates: the last complete month. Start from the summary.",
            "analyst",
            _obj(
                {
                    "metric": {"type": "string", "minLength": 1, "maxLength": 63},
                    "period": {"type": "string", "enum": list(metric_changes.PERIODS), "description": "The last one"},
                    "since": {"type": "string", "description": "First day of the period to explain, YYYY-MM-DD"},
                    "until": {"type": "string", "description": "Day after its last, YYYY-MM-DD"},
                    "compare": {"type": "string", "enum": ["before", "year_before"]},
                    "by": {
                        "type": "array",
                        "maxItems": metric_changes.MAX_SPLITS,
                        "items": {"type": "string"},
                        "description": "Only these dimensions; leave out for all",
                    },
                    "filters": METRIC_FILTERS,
                },
                ["metric"],
            ),
            _explain_metric,
        ),
        Tool(
            "column_lineage",
            "Where a column comes from and goes",
            "The columns that a column's value is computed from (upstream) and the columns computed from it "
            "(downstream), through all SQL models, with the SQL expression of each step.",
            "viewer",
            _obj(
                {"namespace": _IDENT, "table": _IDENT, "column": {"type": "string", "minLength": 1, "maxLength": 255}},
                ["namespace", "table", "column"],
            ),
            _column_lineage,
        ),
        Tool(
            "list_files",
            "List uploaded files",
            "Files that were uploaded to the landing zone and can be loaded into a table, newest first: path, size, "
            "time and format. The contents are not read.",
            "engineer",
            _obj(
                {
                    "contains": {"type": "string", "maxLength": 128, "description": "Part of the path"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 1000},
                }
            ),
            _list_files,
        ),
        Tool(
            "list_pipelines",
            "List pipelines",
            "Registered pipelines with their steps, parameters and last run.",
            "viewer",
            _obj(),
            _list_pipelines,
        ),
        Tool(
            "list_models",
            "List SQL models",
            "Projects, and their SQL models (transformations) with table, output columns, data tests and SQL. "
            "Name a model to get only that one.",
            "viewer",
            _obj({"project": {"type": "string", "minLength": 1, "maxLength": 128}, "model": _IDENT}),
            _list_models,
        ),
        Tool(
            "model_history",
            "History of a SQL model",
            "Changes to one SQL model, the latest first: who changed what and when, and its SQL before that change.",
            "engineer",
            _obj(
                {"project": {"type": "string", "minLength": 1, "maxLength": 128}, "model": _IDENT}, ["project", "model"]
            ),
            _model_history,
        ),
        Tool(
            "list_dashboards",
            "List dashboards",
            "Dashboards with their id, name, project, number of widgets, and whether you may change them.",
            "viewer",
            _obj({"project": {"type": "string", "minLength": 1, "maxLength": 128}}),
            _list_dashboards,
        ),
        Tool(
            "get_dashboard",
            "Get a dashboard",
            "One dashboard (id from list_dashboards) with each widget's id, title, SQL and chart settings. No results.",
            "viewer",
            _obj({"dashboard_id": {"type": "string", "minLength": 1, "maxLength": 64}}, ["dashboard_id"]),
            _get_dashboard,
        ),
        Tool(
            "get_project_files",
            "Read a project as files",
            "The SQL models, dashboards and notebooks of a project (see list_models for projects) as text files by "
            "path: models/<name>.sql and .json, dashboards/<folder>/dashboard.json with one .sql file per widget, "
            "notebooks/<name>.py. Files that do not fit in one answer are listed in omitted: ask for them with paths, "
            "which takes files and folders.",
            "analyst",
            _obj(
                {
                    "project": {"type": "string", "minLength": 1, "maxLength": 128},
                    "paths": {"type": "array", "maxItems": 200, "items": {"type": "string"}},
                },
                ["project"],
            ),
            _get_project_files,
        ),
        Tool(
            "list_runs",
            "List pipeline runs",
            "Recent pipeline runs (newest first), optionally for one pipeline.",
            "viewer",
            _obj(
                {
                    "pipeline": {"type": "string", "maxLength": 128},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                }
            ),
            _list_runs,
        ),
        Tool(
            "find_tables",
            "Find tables by meaning",
            "Semantic search: tables whose name, description and column descriptions best match a question in "
            "plain language (for example 'daily revenue per customer'). Use it when you do not know the table name. "
            "not_loaded_yet names pipelines that would load such data, but have not run.",
            "viewer",
            _obj(
                {
                    "query": {"type": "string", "minLength": 2, "maxLength": 500},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 50},
                },
                ["query"],
            ),
            _find_tables,
        ),
        Tool(
            "get_run",
            "Pipeline run details",
            "One pipeline run: status, parameters, timings, each step's status and error, and its last log lines. "
            "Use it to explain why a run failed.",
            "viewer",
            _obj(
                {
                    "run_id": {"type": "string", "minLength": 1, "maxLength": 32},
                    "log_lines": {"type": "integer", "minimum": 0, "maximum": 200},
                },
                ["run_id"],
            ),
            _get_run,
        ),
        Tool(
            "profile_table",
            "Profile a table",
            "Column statistics of a table: row count, and per column the type, null count, approximate distinct "
            "count, min, max and mean.",
            "analyst",
            _obj({"namespace": _IDENT, "table": _IDENT}, ["namespace", "table"]),
            _profile_table,
        ),
        Tool(
            "preview_table",
            "Preview a table",
            "First rows of a table.",
            "analyst",
            _obj(
                {"namespace": _IDENT, "table": _IDENT, "limit": {"type": "integer", "minimum": 1, "maximum": 100}},
                ["namespace", "table"],
            ),
            _preview_table,
        ),
        Tool(
            "search_rows",
            "Search rows by meaning",
            "Rows of a table whose text best matches a question in plain language, also when the words differ. For "
            "tables that were made searchable. The score says how close a row is, not that it answers the question.",
            "analyst",
            _obj(
                {
                    "namespace": _IDENT,
                    "table": _IDENT,
                    "query": {"type": "string", "minLength": 2, "maxLength": 1000},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 50},
                },
                ["namespace", "table", "query"],
            ),
            _search_rows,
        ),
        Tool(
            "run_sql",
            "Run a read-only SQL query",
            "Run one read-only SQL statement (SELECT, WITH, DESCRIBE, SHOW, SUMMARIZE, EXPLAIN) with DuckDB. "
            "Reference tables as lakehouse.<namespace>.<table>. Writes, DDL, ATTACH, file and network access "
            "are rejected.",
            "analyst",
            _obj(
                {
                    "sql": {"type": "string", "minLength": 1, "maxLength": 100_000},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 1000, "description": "Max rows returned"},
                },
                ["sql"],
            ),
            _run_sql,
        ),
    )
}


TOOLS.update({t.name: t for t in WRITE_TOOLS})


# ---- resources and prompts -------------------------------------------------------------------------------------------
# Resources expose catalog metadata by URI so clients can attach it as context; each URI maps onto one read-only tool.

RESOURCE_NOT_FOUND = -32002
_ID = r"([a-z][a-z0-9_]{0,62})"
RESOURCES = (
    {
        "uri": "olh://namespaces",
        "name": "namespaces",
        "title": "Namespaces",
        "description": "Every lakehouse namespace with its medallion layer and properties.",
        "mimeType": "application/json",
    },
    {
        "uri": "olh://pipelines",
        "name": "pipelines",
        "title": "Pipelines",
        "description": "The installed pipelines with their steps, schedules and latest runs.",
        "mimeType": "application/json",
    },
)
RESOURCE_TEMPLATES = (
    {
        "uriTemplate": "olh://namespaces/{namespace}/tables",
        "name": "tables",
        "title": "Tables in a namespace",
        "mimeType": "application/json",
    },
    {
        "uriTemplate": "olh://tables/{namespace}/{table}",
        "name": "table",
        "title": "Table schema and snapshots",
        "mimeType": "application/json",
    },
    {
        "uriTemplate": "olh://tables/{namespace}/{table}/lineage",
        "name": "table-lineage",
        "title": "Table lineage",
        "mimeType": "application/json",
    },
)
_RESOURCE_ROUTES: tuple[tuple[re.Pattern[str], str, tuple[str, ...]], ...] = (
    (re.compile(r"olh://namespaces"), "list_namespaces", ()),
    (re.compile(r"olh://pipelines"), "list_pipelines", ()),
    (re.compile(rf"olh://namespaces/{_ID}/tables"), "list_tables", ("namespace",)),
    (re.compile(rf"olh://tables/{_ID}/{_ID}"), "describe_table", ("namespace", "table")),
    (re.compile(rf"olh://tables/{_ID}/{_ID}/lineage"), "table_lineage", ("namespace", "table")),
)


def read_resource(p: Principal, params: dict[str, Any]) -> dict[str, Any]:
    uri = params.get("uri")
    if not isinstance(uri, str):
        raise LookupError("uri must be a string")
    for pattern, tool, names in _RESOURCE_ROUTES:
        m = pattern.fullmatch(uri)
        if m:
            out = call_tool(p, {"name": tool, "arguments": dict(zip(names, m.groups(), strict=True))})
            if out["isError"]:
                raise FileNotFoundError(out["content"][0]["text"])
            return {"contents": [{"uri": uri, "mimeType": "application/json", "text": out["content"][0]["text"]}]}
    raise FileNotFoundError(f"Resource not found: {uri}")


@dataclass(frozen=True)
class Prompt:
    name: str
    title: str
    description: str
    min_role: str
    arguments: tuple[tuple[str, str], ...]  # (name, description); all required
    template: str

    def spec(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "title": self.title,
            "description": self.description,
            "arguments": [{"name": n, "description": d, "required": True} for n, d in self.arguments],
        }


PROMPTS: dict[str, Prompt] = {
    pr.name: pr
    for pr in (
        Prompt(
            "explore_table",
            "Explore a table",
            "Explain what a table holds, how fresh and trustworthy it is, and where it comes from.",
            "viewer",
            (("namespace", "Namespace, e.g. gld_markets"), ("table", "Table name")),
            "Explain the OpenLakehouse table lakehouse.{namespace}.{table}. Use describe_table for its columns, "
            "partitioning and latest snapshot (how fresh it is), table_quality for recent data-quality results and "
            "table_lineage for its upstream tables and the pipeline that writes it. Summarise what one row "
            "represents, the key columns, freshness, any failing checks, and where the data comes from.",
        ),
        Prompt(
            "answer_with_sql",
            "Answer a question with SQL",
            "Find the right Gold tables, write a read-only DuckDB query and answer a question from its result.",
            "analyst",
            (("question", "The question to answer from the lakehouse"),),
            "Answer this question from the OpenLakehouse lakehouse: {question}\n\n"
            "Prefer Gold (gld_) tables. Find candidates with search_catalog or list_namespaces and list_tables, "
            "check their columns with describe_table, then run one read-only DuckDB query with run_sql, "
            "referencing tables as lakehouse.<namespace>.<table>. Show the SQL you ran and answer from its result; "
            "say so if the data cannot answer the question.",
        ),
    )
}


def visible_prompts(p: Principal) -> list[Prompt]:
    return [pr for pr in PROMPTS.values() if p.has_role(pr.min_role)]


def get_prompt(p: Principal, params: dict[str, Any]) -> dict[str, Any]:
    name = params.get("name")
    prompt = PROMPTS.get(name) if isinstance(name, str) else None
    if prompt is None or not p.has_role(prompt.min_role):
        raise LookupError(f"Unknown prompt: {name!r}")
    args = params.get("arguments") or {}
    if not isinstance(args, dict):
        raise LookupError("arguments must be an object")
    values: dict[str, str] = {}
    for arg, _ in prompt.arguments:
        v = args.get(arg)
        if not isinstance(v, str) or not v.strip():
            raise LookupError(f"Missing required argument: {arg}")
        if arg in ("namespace", "table") and not re.fullmatch(_ID, v):
            raise LookupError(f"{arg} is not a valid identifier")
        if len(v) > 1000:
            raise LookupError(f"{arg} is too long")
        values[arg] = v.strip()
    text = prompt.template.format(**values)
    return {
        "description": prompt.description,
        "messages": [{"role": "user", "content": {"type": "text", "text": text}}],
    }


# ---- argument validation -------------------------------------------------------------------------------------------


def validate_args(schema: dict[str, Any], args: Any) -> dict[str, Any]:
    """Validate against the (small) subset of JSON Schema the tools use."""
    if args is None:
        args = {}
    if not isinstance(args, dict):
        raise ValueError("arguments must be an object")
    props = schema.get("properties", {})
    unknown = set(args) - set(props)
    if unknown:
        raise ValueError(f"unknown argument(s): {', '.join(sorted(unknown))}")
    for name in schema.get("required", []):
        if name not in args:
            raise ValueError(f"missing required argument: {name}")
    for name, value in args.items():
        spec = props[name]
        if spec["type"] == "string":
            if not isinstance(value, str):
                raise ValueError(f"{name} must be a string")
            if len(value) < spec.get("minLength", 0) or len(value) > spec.get("maxLength", 10**9):
                raise ValueError(f"{name} has an invalid length")
            if "pattern" in spec and not re.fullmatch(spec["pattern"].strip("^$"), value):
                raise ValueError(f"{name} is not a valid identifier")
        elif spec["type"] == "integer":
            if isinstance(value, bool) or not isinstance(value, int):
                raise ValueError(f"{name} must be an integer")
            if value < spec.get("minimum", -(10**18)) or value > spec.get("maximum", 10**18):
                raise ValueError(f"{name} is out of range")
        elif spec["type"] == "array":
            if not isinstance(value, list):
                raise ValueError(f"{name} must be an array")
            if len(value) < spec.get("minItems", 0) or len(value) > spec.get("maxItems", 500):
                raise ValueError(f"{name} must have {spec.get('minItems', 0)} to {spec.get('maxItems', 500)} items")
            if spec.get("items", {}).get("type") == "object" and not all(isinstance(v, dict) for v in value):
                raise ValueError(f"every item of {name} must be an object")
        elif spec["type"] == "object":
            if not isinstance(value, dict) or len(value) > 500:
                raise ValueError(f"{name} must be an object with at most 500 entries")
            inner = spec.get("additionalProperties")
            if isinstance(inner, dict) and inner.get("type") == "string":
                bad = [k for k, v in value.items() if not isinstance(v, str) or len(v) > inner.get("maxLength", 10**9)]
                if bad:
                    raise ValueError(f"{name}.{bad[0]} must be a string of at most {inner.get('maxLength')} chars")
    return args


# ---- JSON-RPC dispatch -----------------------------------------------------------------------------------------------


def _error(id_: Any, code: int, message: str, data: Any = None) -> dict[str, Any]:
    err: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        err["data"] = data
    return {"jsonrpc": "2.0", "id": id_, "error": err}


def _result(id_: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": id_, "result": result}


def _tool_error(text: str) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}], "isError": True}


def visible_tools(p: Principal) -> list[Tool]:
    from .. import actions

    writes = actions.offered_to(p)
    return [t for t in TOOLS.values() if p.has_role(t.min_role) and (writes or not t.write)]


def needs_write_scope(p: Principal, msg: Any) -> bool:
    """A single ``tools/call`` of a write tool with an OAuth token that lacks ``mcp:write`` (step-up, ADR-0052)."""
    from .. import actions

    if not isinstance(msg, dict) or msg.get("method") != "tools/call" or not actions.offered_to(p):
        return False
    params = msg.get("params")
    tool = TOOLS.get(params.get("name")) if isinstance(params, dict) and isinstance(params.get("name"), str) else None
    return bool(tool and tool.write and not actions.has_write_scope(p))


def call_tool(p: Principal, params: dict[str, Any]) -> dict[str, Any]:
    name = params.get("name")
    tool = TOOLS.get(name) if isinstance(name, str) else None
    if tool is None or (tool.write and tool not in visible_tools(p)):
        raise LookupError(f"Unknown tool: {name!r}")
    if tool.write:
        from .. import actions

        if not actions.has_write_scope(p):
            audit("mcp.tool", "denied", p.username, name, "token lacks scope mcp:write")
            return _tool_error("This tool needs the mcp:write scope: reconnect and allow change requests")
    if not p.has_role(tool.min_role):
        audit("mcp.tool", "denied", p.username, name, f"requires role {tool.min_role}, has {p.role}")
        return _tool_error(f"Tool '{name}' requires role '{tool.min_role}' or higher")
    try:
        args = validate_args(tool.input_schema, params.get("arguments"))
    except ValueError as e:
        raise LookupError(f"Invalid arguments for {name}: {e}") from None
    try:
        out = tool.fn(replace(p, shares=False), args)  # a model gets the result (ADR-0110)
    except HTTPException as e:
        audit("mcp.tool", "failed", p.username, name, str(e.detail)[:500])
        return _tool_error(str(e.detail))
    except ValueError as e:
        audit("mcp.tool", "failed", p.username, name, str(e)[:500])
        return _tool_error(str(e))
    except Exception as e:  # noqa: BLE001 — report to the model, keep the server up
        log.exception("MCP tool %s failed", name)
        audit("mcp.tool", "failed", p.username, name, f"{type(e).__name__}: {e}"[:500])
        return _tool_error(f"Tool failed: {type(e).__name__}")
    detail = json.dumps(args)[:500] if name != "run_sql" else str(args.get("sql", ""))[:500]
    audit("mcp.tool", "allowed", p.username, name, detail)
    text = json.dumps(out, default=str)
    return {"content": [{"type": "text", "text": text}], "structuredContent": json.loads(text), "isError": False}


CAPABILITIES = {
    "tools": {"listChanged": False},
    "resources": {"listChanged": False, "subscribe": False},
    "prompts": {"listChanged": False},
}
# Methods whose results carry ``ttlMs`` and ``cacheScope`` in revision 2026-07-28
_MODERN_ONLY = {"server/discover"}
_LEGACY_ONLY = {"initialize", "ping"}


def is_modern(msg: Any) -> bool:
    """A 2026-07-28 request: it names its protocol version in ``params._meta`` instead of negotiating one."""
    params = msg.get("params") if isinstance(msg, dict) else None
    meta = params.get("_meta") if isinstance(params, dict) else None
    return isinstance(meta, dict) and META_VERSION in meta


def _modern_meta_error(id_: Any, params: dict[str, Any]) -> dict[str, Any] | None:
    meta = params.get("_meta")
    version = meta.get(META_VERSION) if isinstance(meta, dict) else None
    if not isinstance(version, str) or not version:
        return _error(id_, INVALID_PARAMS, f"params._meta must name {META_VERSION}")
    if version not in MODERN_VERSIONS:
        return _error(
            id_,
            UNSUPPORTED_PROTOCOL_VERSION,
            f"Unsupported protocol version {version}",
            {"supported": list(SUPPORTED_VERSIONS), "requested": version},
        )
    if not isinstance(meta.get(META_CLIENT_CAPABILITIES), dict):
        return _error(id_, INVALID_PARAMS, f"params._meta must carry {META_CLIENT_CAPABILITIES} (an object)")
    info = meta.get(META_CLIENT_INFO)
    if info is not None and not isinstance(info, dict):
        return _error(id_, INVALID_PARAMS, f"{META_CLIENT_INFO} must be an object")
    return None


def _decorate(method: str, reply: dict[str, Any]) -> dict[str, Any]:
    """Add the fields every 2026-07-28 result carries."""
    result = reply.get("result")
    if isinstance(result, dict):
        result["resultType"] = "complete"
        result.setdefault("_meta", {})[META_SERVER_INFO] = SERVER_INFO
        if method in TTL_MS:
            result["ttlMs"] = TTL_MS[method]
            result["cacheScope"] = CACHE_SCOPE
    return reply


def discover() -> dict[str, Any]:
    return {
        "supportedVersions": list(SUPPORTED_VERSIONS),
        "capabilities": CAPABILITIES,
        "instructions": INSTRUCTIONS,
    }


def handle(p: Principal, msg: Any) -> dict[str, Any] | None:
    """Handle one JSON-RPC message; ``None`` for notifications and responses (nothing to send back)."""
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
        return _error(None, INVALID_REQUEST, "Invalid JSON-RPC 2.0 message")
    method, id_ = msg.get("method"), msg.get("id")
    if method is None:
        return None  # a response to a server request; we never send any
    if "id" not in msg:
        return None  # notification (notifications/initialized, notifications/cancelled, ...)
    params = msg.get("params") or {}
    if not isinstance(params, dict):
        return _error(id_, INVALID_PARAMS, "params must be an object")
    modern = is_modern(msg)
    if modern:
        if (err := _modern_meta_error(id_, params)) is not None:
            return err
        if method in _LEGACY_ONLY:
            return _error(id_, METHOD_NOT_FOUND, f"Method not found: {method}")
    elif method in _MODERN_ONLY:
        return _error(id_, METHOD_NOT_FOUND, f"Method not found: {method}")
    reply = _dispatch(p, method, id_, params, modern)
    return _decorate(method, reply) if modern else reply


def _dispatch(p: Principal, method: Any, id_: Any, params: dict[str, Any], modern: bool) -> dict[str, Any]:
    if method == "initialize":
        requested = params.get("protocolVersion")
        version = requested if requested in LEGACY_VERSIONS else LATEST_VERSION
        return _result(
            id_,
            {
                "protocolVersion": version,
                "capabilities": CAPABILITIES,
                "serverInfo": SERVER_INFO,
                "instructions": INSTRUCTIONS,
            },
        )
    if method == "server/discover":
        return _result(id_, discover())
    if method == "ping":
        return _result(id_, {})
    if method == "tools/list":
        return _result(id_, {"tools": [t.spec() for t in visible_tools(p)]})
    if method == "tools/call":
        try:
            return _result(id_, call_tool(p, params))
        except LookupError as e:
            return _error(id_, INVALID_PARAMS, str(e))
    if method == "resources/list":
        return _result(id_, {"resources": list(RESOURCES)})
    if method == "resources/templates/list":
        return _result(id_, {"resourceTemplates": list(RESOURCE_TEMPLATES)})
    if method == "resources/read":
        try:
            return _result(id_, read_resource(p, params))
        except FileNotFoundError as e:
            # 2026-07-28 reports an unknown resource as invalid params; older revisions used -32002.
            return _error(id_, INVALID_PARAMS if modern else RESOURCE_NOT_FOUND, str(e))
        except LookupError as e:
            return _error(id_, INVALID_PARAMS, str(e))
    if method == "prompts/list":
        return _result(id_, {"prompts": [pr.spec() for pr in visible_prompts(p)]})
    if method == "prompts/get":
        try:
            return _result(id_, get_prompt(p, params))
        except LookupError as e:
            return _error(id_, INVALID_PARAMS, str(e))
    return _error(id_, METHOD_NOT_FOUND, f"Method not found: {method}")


# ---- 2026-07-28 HTTP headers ---------------------------------------------------------------------------------------

_SENTINEL = re.compile(r"=\?base64\?([A-Za-z0-9+/]*={0,2})\?=")
# The request field each method's ``Mcp-Name`` header must repeat
_NAME_FIELD = {"tools/call": "name", "prompts/get": "name", "resources/read": "uri"}


def decode_header(value: str) -> str | None:
    """Header values that are not plain ASCII travel as ``=?base64?<data>?=``; ``None`` when that is malformed."""
    m = _SENTINEL.fullmatch(value.strip())
    if not m:
        return value.strip()
    try:
        return base64.b64decode(m.group(1), validate=True).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError):
        return None


def header_error(msg: dict[str, Any], headers: Any) -> dict[str, Any] | None:
    """The routing headers of a 2026-07-28 request must repeat its body, so proxies and gateways that route on
    them see what the server will do."""
    id_, method = msg.get("id"), msg.get("method")
    version = msg["params"]["_meta"][META_VERSION]
    sent = headers.get("mcp-protocol-version")
    if sent is None or sent.strip() != version:
        return _error(id_, HEADER_MISMATCH, f"MCP-Protocol-Version header must be {version}")
    sent = headers.get("mcp-method")
    if sent is None or decode_header(sent) != method:
        return _error(id_, HEADER_MISMATCH, "Mcp-Method header must match the request method")
    field = _NAME_FIELD.get(method) if isinstance(method, str) else None
    if field is not None:
        sent = headers.get("mcp-name")
        if sent is None or decode_header(sent) != msg["params"].get(field):
            return _error(id_, HEADER_MISMATCH, f"Mcp-Name header must match params.{field}")
    return None


def http_status(reply: dict[str, Any]) -> int:
    """HTTP status of a 2026-07-28 reply: an unknown method is a 404, every other reply a 200."""
    return 404 if (reply.get("error") or {}).get("code") == METHOD_NOT_FOUND else 200


def _origin_ok(request: Request) -> bool:
    """MCP clients are programs and send no ``Origin``. A browser page may call the endpoint only when its origin
    is listed in ``OLH_MCP_ALLOWED_ORIGINS`` (the Host header is not trusted for this: DNS rebinding controls it)."""
    origin = request.headers.get("origin")
    if not origin:
        return True
    allowed = {o.strip().rstrip("/") for o in get_settings().mcp_allowed_origins.split(",") if o.strip()}
    return origin.rstrip("/") in allowed


def _unauthorized(request: Request, detail: str, error: str | None = None) -> JSONResponse:
    # The challenge names the Protected Resource Metadata, so OAuth-capable clients can sign the user in (ADR-0051).
    return JSONResponse(
        {"detail": detail}, status_code=401, headers={"WWW-Authenticate": oauth.challenge(request, error)}
    )


@router.post("/mcp")
async def mcp_post(request: Request) -> Response:
    if not get_settings().mcp_enabled:
        raise HTTPException(404, "MCP server is disabled (OLH_MCP_ENABLED=false)")
    if not _origin_ok(request):
        audit("mcp.request", "denied", None, "/api/mcp", f"origin {request.headers.get('origin')!r}")
        return JSONResponse({"detail": "Origin not allowed"}, status_code=403)
    auth = request.headers.get("authorization", "")
    scheme, _, token = auth.partition(" ")
    if scheme.lower() != "bearer" or not token:
        return _unauthorized(request, "Not authenticated")
    with session_scope() as db:
        if oauth.is_mcp_token(token):
            mp = oauth.principal_from_access_token(token, request, db) if oauth.enabled() else None
            if mp is None:
                audit("auth.token", "denied", None, "/api/mcp", "invalid, expired, revoked or foreign MCP token")
                return _unauthorized(request, "Invalid or expired token", "invalid_token")
            p = mp
        else:
            try:
                p = current_principal(request, HTTPAuthorizationCredentials(scheme="Bearer", credentials=token), db)
            except HTTPException as e:
                return _unauthorized(request, str(e.detail), "invalid_token")
    try:
        body = json.loads(await request.body())
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JSONResponse(_error(None, PARSE_ERROR, "Parse error"), status_code=400)
    pv = request.headers.get("mcp-protocol-version")
    if pv is not None and pv not in SUPPORTED_VERSIONS:
        data = {"supported": list(SUPPORTED_VERSIONS), "requested": pv}
        err = _error(None, UNSUPPORTED_PROTOCOL_VERSION, f"Unsupported protocol version {pv}", data)
        return JSONResponse(err, status_code=400)
    if isinstance(body, list):  # JSON-RPC batch (2025-03-26)
        if not body:
            return JSONResponse(_error(None, INVALID_REQUEST, "Empty batch"), status_code=400)
        if any(is_modern(m) for m in body):
            return JSONResponse(
                _error(None, INVALID_REQUEST, "Batches are not part of protocol 2026-07-28"), status_code=400
            )
        replies = [r for m in body if (r := await run_in_threadpool(handle, p, m)) is not None]
        return JSONResponse(replies) if replies else Response(status_code=202)
    modern = is_modern(body) or (pv in MODERN_VERSIONS and isinstance(body, dict) and "id" in body)
    if modern:
        params = body.get("params") if isinstance(body.get("params"), dict) else {}
        err = _modern_meta_error(body.get("id"), params) or header_error(body, request.headers)
        if err is not None:
            return JSONResponse(err, status_code=400)
    if needs_write_scope(p, body):
        www = oauth.challenge(request, "insufficient_scope").replace('scope="mcp"', 'scope="mcp mcp:write"')
        return JSONResponse(
            {"detail": "This tool needs the mcp:write scope"}, status_code=403, headers={"WWW-Authenticate": www}
        )
    reply = await run_in_threadpool(handle, p, body)
    if reply is None:
        return Response(status_code=202)
    return JSONResponse(reply, status_code=http_status(reply) if modern else 200)


@router.get("/mcp")
def mcp_get() -> Response:
    # No server-initiated stream: the specification lets the server answer 405 here.
    return Response(status_code=405, headers={"Allow": "POST"})


@router.delete("/mcp")
def mcp_delete() -> Response:
    # Stateless server: there is no session to terminate.
    return Response(status_code=405, headers={"Allow": "POST"})
