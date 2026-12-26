"""Where a column comes from and what it goes into, through the SQL models (ADR-0095).

Read from the SQL that is stored now, like ``usage``. An edge says that the value of one column is computed from
another. Columns that only filter, join or sort are not values and are not edges.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

import sqlglot
from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlglot import exp
from sqlglot.lineage import lineage

from . import transform as tf
from .db import LineageEdge, Project, SqlModel
from .lakehouse.query import CATALOG_ALIAS
from .usage import BUILD_PIPELINE

log = logging.getLogger(__name__)
MAX_EDGES = 200  # per direction

Column = tuple[str, str | None]  # (namespace.table, column); None when the column is not known
Schemas = tuple[tuple[str, tuple[tuple[str, str], ...]], ...]


@lru_cache(maxsize=512)
def trace(sql: str, schemas: Schemas) -> dict[str, tuple[str, tuple[Column, ...]]] | None:
    """For each output column of a query: its expression, and the table columns its value is computed from. None when
    the query cannot be read."""
    known: dict[str, Any] = {}
    for ident, columns in schemas:
        ns, table = ident.split(".", 1)
        known.setdefault(ns, {})[table] = dict(columns)
    try:
        roots = lineage(None, sql, schema={CATALOG_ALIAS: known} if known else {}, dialect="duckdb")
    except (sqlglot.errors.SqlglotError, ValueError, KeyError, RecursionError) as e:
        log.info("no column lineage: %s", e)
        return None
    out = {}
    for name, root in roots.items():
        found: dict[Column, None] = {}
        for node in root.walk():
            if node.downstream or not isinstance(node.source, exp.Table):
                continue
            t = node.source
            if t.catalog.lower() in ("", CATALOG_ALIAS) and t.db:
                column = None if node.name.endswith("*") else exp.to_column(node.name).name
                found[(f"{t.db}.{t.name}".lower(), column)] = None
        shown = root.expression.unalias().sql("duckdb") if isinstance(root.expression, exp.Expr) else name
        out[name] = (shown[:300], tuple(found))
    return out


@dataclass(frozen=True)
class _Model:
    name: str
    project: str
    table: str
    sql: str
    reads: tuple[str, ...]


def _models(db: Session) -> list[_Model]:
    out = []
    for proj in db.scalars(select(Project).order_by(Project.name)):
        rows = db.scalars(select(SqlModel).where(SqlModel.project_id == proj.id).order_by(SqlModel.name)).all()
        by_name = {r.name: tf.row_to_def(r) for r in rows}
        for m in by_name.values():
            try:
                sql = tf.compile_sql(m, by_name, incremental=False)
            except tf.ModelError:
                continue
            out.append(_Model(m.name, proj.name, m.table, sql, tuple(t.lower() for t in tf.source_tables(sql))))
    return out


class Lineage:
    """``columns_of`` gives the columns and types of a table, or None when it is not there or not readable."""

    def __init__(self, db: Session, columns_of: Callable[[str], list[tuple[str, str]] | None]):
        self.db = db
        self.models = _models(db)
        self.by_table = {m.table.lower(): m for m in self.models}
        self.columns_of = lru_cache(maxsize=None)(columns_of)
        self.unread: set[str] = set()

    def _trace(self, m: _Model) -> dict[str, tuple[str, tuple[Column, ...]]]:
        schemas = tuple((t, tuple(cols)) for t in sorted(set(m.reads)) if (cols := self.columns_of(t)))
        out = trace(m.sql, schemas)
        if out is None:
            self.unread.add(f"{m.project}/{m.name}")
        return out or {}

    def _into(self, table: str, column: str) -> list[dict[str, Any]]:
        """The columns that ``table.column`` is computed from: by the model that builds it, else the pipeline."""
        m = self.by_table.get(table)
        if m is None:
            rows = self.db.execute(
                select(LineageEdge.source, LineageEdge.pipeline)
                .where(LineageEdge.target == table, LineageEdge.source != table, LineageEdge.pipeline != BUILD_PIPELINE)
                .distinct()
                .order_by(LineageEdge.source)
            )
            return [
                {"from_table": s, "from_column": None, "to_table": table, "to_column": column, "pipeline": p}
                for s, p in rows
            ]
        for name, (sql, sources) in self._trace(m).items():
            if name.lower() == column.lower():
                return [self._edge(m, src, name, sql) for src in sources]
        return []

    def _out_of(self, table: str, column: str) -> list[dict[str, Any]]:
        return [
            self._edge(m, src, name, sql)
            for m in self.models
            if table in m.reads
            for name, (sql, sources) in self._trace(m).items()
            for src in sources
            if src[0] == table and src[1] is not None and src[1].lower() == column.lower()
        ]

    def _edge(self, m: _Model, src: Column, name: str, sql: str) -> dict[str, Any]:
        ends = {"from_table": src[0], "from_column": src[1], "to_table": m.table, "to_column": name}
        return {**ends, "model": m.name, "project": m.project, "expression": sql}

    def walk(self, table: str, column: str, up: bool) -> list[dict[str, Any]]:
        """All edges, nearest first. ``from_column`` is None where the column is not known; the walk ends there."""
        table = table.lower()
        out: list[dict[str, Any]] = []
        seen, queue = {(table, column.lower())}, [(table, column)]
        side = "from" if up else "to"
        while queue and len(out) < MAX_EDGES:
            here = queue.pop(0)
            for e in self._into(*here) if up else self._out_of(*here):
                out.append(e)
                t, c = e[f"{side}_table"], e[f"{side}_column"]
                if c is not None and (t.lower(), c.lower()) not in seen:
                    seen.add((t.lower(), c.lower()))
                    queue.append((t.lower(), c))
        return out[:MAX_EDGES]
