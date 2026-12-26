"""What uses a table, or one of its columns (ADR-0068): SQL models, dashboards, saved queries and pipelines.

Read from the SQL that is stored now, so a use shows up before anything has run. Column use errs on the side of
reporting too much: ``columns`` is None when a query takes every column (``SELECT *``) or cannot be read closely enough.
"""

from __future__ import annotations

from typing import Any

import sqlglot
from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlglot import exp
from sqlglot.optimizer.scope import Scope, traverse_scope

from . import metric_defs
from . import transform as tf
from .dashboards import widget_sql
from .db import Dashboard, LineageEdge, MetricDef, Project, SavedQuery, SqlModel
from .lakehouse.query import CATALOG_ALIAS, SqlRejected
from .security import Principal

BUILD_PIPELINE = "sql_models"  # its lineage edges are the SQL models, which are read from their SQL instead


def _is_table(t: exp.Expression, ident: str) -> bool:
    return (
        isinstance(t, exp.Table)
        and t.catalog.lower() in ("", CATALOG_ALIAS)
        and f"{t.db}.{t.name}".lower() == ident.lower()
    )


def _scope_columns(scope: Scope, aliases: set[str], known: set[str] | None) -> set[str] | None:
    """The columns this SELECT may take from the table that ``aliases`` stand for; None for all of them."""
    sources = {s.lower() for s in scope.sources}
    out: set[str] = set()
    if any(s.args.get("pivots") for s in scope.sources.values() if isinstance(s, exp.Table)):
        return None
    if any(True for _ in scope.find_all(exp.Columns)):  # DuckDB's COLUMNS(...) picks columns by pattern
        return None
    for e in scope.expression.selects:
        if isinstance(e, exp.Star) or (
            isinstance(e, exp.Column) and isinstance(e.this, exp.Star) and e.table.lower() in aliases
        ):
            return None
    for join in scope.expression.args.get("joins") or []:
        if join.args.get("method"):  # NATURAL: matches on whatever names the tables share
            return None
        out |= {i.name.lower() for i in join.args.get("using") or []}
    for c in scope.columns:
        table = c.table.lower()
        if table in aliases:
            out.add(c.name.lower())
        elif not table and c.name.lower() in aliases:  # the whole row as one value
            return None
        elif not table:
            out.add(c.name.lower())
        elif known is not None and table not in sources:  # ``col.field`` of a struct, or an outer query's column
            out.add(table)
    return out if known is None else out & known


def columns_used(sql: str, ident: str, columns: list[str] | None, engine: str = "duckdb") -> tuple[bool, list | None]:
    """Whether ``sql`` reads the table ``ident`` (``namespace.table``), and which of its ``columns`` it names."""
    try:
        tree = sqlglot.parse_one(sql, read=engine)
    except sqlglot.errors.SqlglotError:
        return ident.lower() in sql.lower(), None
    if not any(_is_table(t, ident) for t in tree.find_all(exp.Table)):
        return False, []
    known = None if columns is None else {c.lower(): c for c in columns}
    used: set[str] = set()
    found = False
    try:
        for scope in traverse_scope(tree):
            aliases = {name.lower() for name, src in scope.sources.items() if _is_table(src, ident)}
            if not aliases:
                continue
            found = True
            part = None
            if isinstance(scope.expression, exp.Select):
                part = _scope_columns(scope, aliases, None if known is None else set(known))
            if part is None:
                return True, None
            used |= part
    except sqlglot.errors.SqlglotError:
        return True, None
    if not found:
        return True, None
    return True, sorted(used) if known is None else [c for low, c in known.items() if low in used]


def _model_uses(db: Session, ident: str, columns: list[str] | None) -> list[dict[str, Any]]:
    out = []
    for proj in db.scalars(select(Project).order_by(Project.name)):
        rows = db.scalars(select(SqlModel).where(SqlModel.project_id == proj.id).order_by(SqlModel.name)).all()
        by_name = {r.name: tf.row_to_def(r) for r in rows}
        for m in by_name.values():
            if m.table == ident:
                continue
            try:
                sql = tf.compile_sql(m, by_name, incremental=m.incremental)
            except tf.ModelError:
                continue
            reads, cols = columns_used(sql, ident, columns)
            if reads:
                out.append({"kind": "model", "name": m.name, "project": proj.name, "table": m.table, "columns": cols})
    return out


def table_usage(
    db: Session, p: Principal, ident: str, columns: list[str] | None, column: str | None = None
) -> list[dict[str, Any]]:
    """Everything that reads ``ident`` directly. With ``column``, only what uses that column or may use it."""
    out = _model_uses(db, ident, columns)
    saved = {q.id: q for q in db.scalars(select(SavedQuery).order_by(SavedQuery.name))}
    for d in db.scalars(select(Dashboard).order_by(Dashboard.name)):
        for w in d.widgets:
            try:
                sql = widget_sql(w, db)
            except SqlRejected:  # its saved query or metric is gone
                continue
            reads, cols = columns_used(sql, ident, columns, w.engine)
            if reads:
                out.append(
                    {"kind": "dashboard", "name": d.name, "id": d.id, "project": d.project, "widget": w.title}
                    | {"columns": cols}
                )
    for m in db.scalars(select(MetricDef).order_by(MetricDef.name)):
        if ident not in {m.table_name, *(x["table"] for x in m.lookups)}:
            continue
        reads, cols = columns_used(metric_defs.everything(m), ident, columns)
        if reads:
            out.append({"kind": "metric", "name": m.name, "columns": cols})
    if p.has_role("analyst"):  # saved queries are for people who may run SQL
        for q in saved.values():
            reads, cols = columns_used(q.sql, ident, columns)
            if reads:
                out.append({"kind": "saved_query", "name": q.name, "id": q.id, "columns": cols})
    edges = db.execute(
        select(LineageEdge.pipeline, LineageEdge.target)
        .where(LineageEdge.source == ident, LineageEdge.target != ident, LineageEdge.pipeline != BUILD_PIPELINE)
        .where(~LineageEdge.target.contains(":"))
        .distinct()
        .order_by(LineageEdge.pipeline, LineageEdge.target)
    )
    out += [{"kind": "pipeline", "name": name, "table": target, "columns": None} for name, target in edges]
    if column is None:
        return out
    return [u for u in out if u["columns"] is None or column.lower() in {c.lower() for c in u["columns"]}]
