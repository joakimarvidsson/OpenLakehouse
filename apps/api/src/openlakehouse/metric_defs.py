"""Metrics that are defined once (ADR-0096): an aggregate over one table, with the columns it may be split by.

People, the assistant and connected apps ask for a metric by name, and ``compile_query`` writes the SQL. So "revenue"
is the same number everywhere, and a small model does not have to write the SQL for it. Everything a definition or a
question brings in is parsed and written again from the parsed form; no text is pasted into a query.
"""

from __future__ import annotations

import re
from collections.abc import Collection
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Literal

import sqlglot
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlglot import exp

from .db import MetricDef, session_scope
from .lakehouse.query import CATALOG_ALIAS

NAME = re.compile(r"[a-z][a-z0-9_]{0,62}")
GRAINS = ("day", "week", "month", "quarter", "year")
FIELDS = ("name", "description", "table", "expression", "filter", "time_column", "dimensions", "unit")
COMPARE: dict[str, type[exp.Expr]] = {
    "=": exp.EQ,
    "!=": exp.NEQ,
    "<": exp.LT,
    "<=": exp.LTE,
    ">": exp.GT,
    ">=": exp.GTE,
}
Value = str | int | float | bool


class MetricError(ValueError):
    """The definition or the question does not work; the message says why."""


class MetricIn(BaseModel):
    name: str = Field(min_length=1, max_length=63, description="Lowercase letters, digits and underscores")
    description: str = Field("", max_length=1000, description="What it means, in the words people use")
    table: str = Field(min_length=3, max_length=130, description="namespace.table")
    expression: str = Field(min_length=1, max_length=2000, description="Aggregate SQL, e.g. sum(amount) / count(*)")
    filter: str = Field("", max_length=2000, description="Rows that count, as an SQL condition")
    time_column: str | None = Field(None, max_length=255)
    dimensions: list[str] = Field(default_factory=list, max_length=50, description="Columns to split and filter by")
    unit: str = Field("", max_length=32)


def wrong(e: ValidationError, name: str) -> str:
    """What to correct in a proposed metric, so that a small model can."""
    absent = [str(x["loc"][0]) for x in e.errors() if x["type"] == "missing"]
    if absent:
        hint = "table is the namespace.table with the rows, expression is one aggregate such as sum(amount)"
        return f"{name} is a new metric and needs {' and '.join(absent)}: {hint}"
    first = e.errors()[0]
    return f"{'.'.join(str(x) for x in first['loc'])}: {first['msg']}"


class MetricFilter(BaseModel):
    column: str = Field(max_length=255)
    op: Literal["=", "!=", "<", "<=", ">", ">=", "in"] = "="
    value: Value | list[Value]


class MetricQuery(BaseModel):
    by: list[str] = Field(default_factory=list, max_length=5, description="Dimensions to split by")
    grain: Literal["day", "week", "month", "quarter", "year"] | None = Field(None, description="Split by time")
    since: str | None = Field(None, max_length=32, description="From this date (included), YYYY-MM-DD")
    until: str | None = Field(None, max_length=32, description="Up to this date (not included), YYYY-MM-DD")
    filters: list[MetricFilter] = Field(default_factory=list, max_length=20)
    limit: int = Field(1000, ge=1, le=10_000)


class WidgetMetric(MetricQuery):
    """What a dashboard widget shows of a metric. ``since``, ``until`` and filter values may be a parameter ($name)."""

    name: str = Field(min_length=1, max_length=63)
    since: str | None = Field(None, max_length=33)
    until: str | None = Field(None, max_length=33)
    limit: int = Field(1000, exclude=True)  # the limit of dashboards applies


@dataclass(frozen=True)
class Columns:
    """The columns of a table by lowercase name, with their Iceberg type."""

    types: dict[str, tuple[str, str]]

    def real(self, name: str, what: str) -> str:
        found = self.types.get(name.lower())
        if found is None:
            raise MetricError(f"{what} {name!r} is not a column of the table ({', '.join(n for n, _ in self._all())})")
        return found[0]

    def _all(self) -> list[tuple[str, str]]:
        return list(self.types.values())[:40]


def _parse(sql: str, what: str, columns: Columns) -> exp.Expr:
    try:
        select_ = sqlglot.parse_one(f"SELECT ({sql}\n) AS v", read="duckdb")  # the line break ends a comment
    except sqlglot.errors.SqlglotError as e:
        raise MetricError(f"The {what} is not valid SQL: {str(e).splitlines()[0]}") from None
    if not isinstance(select_, exp.Select) or len(select_.selects) != 1 or set(_clauses(select_)) != {"expressions"}:
        raise MetricError(f"The {what} must be one SQL expression")
    tree = select_.selects[0].unalias()
    tree = tree.unnest() if isinstance(tree, exp.Paren) else tree
    if isinstance(tree, exp.Tuple):
        raise MetricError(f"The {what} must be one SQL expression")
    if tree.find(exp.Query, exp.Table, exp.Window):
        raise MetricError(f"The {what} cannot have a subquery or a window")
    for star in tree.find_all(exp.Star):
        if not isinstance(star.parent, exp.Count):
            raise MetricError(f"The {what} cannot use *, except in count(*)")
    for c in list(tree.find_all(exp.Column)):
        if c.table:
            raise MetricError(f"Write {c.name} without {c.table} in the {what}")
        c.set("this", exp.to_identifier(columns.real(c.name, f"In the {what},"), quoted=True))
    for node in tree.walk():
        node.comments = None
    return tree


def _clauses(select_: exp.Select) -> list[str]:
    return [k for k, v in select_.args.items() if v]


def _table(ident: str) -> exp.Table:
    ns, name = ident.split(".", 1)
    return exp.table_(name, db=ns, catalog=CATALOG_ALIAS)


def _column(name: str) -> exp.Column:
    return exp.column(exp.to_identifier(name, quoted=True))


def check(m: MetricIn, columns: Columns) -> tuple[MetricIn, str]:
    """The definition as it is stored, and a query that fails when the expression is not an aggregate."""
    if not NAME.fullmatch(m.name):
        raise MetricError("A metric name starts with a letter and has lowercase letters, digits and underscores")
    expression = _parse(m.expression, "expression", columns)
    if not (expression.find(exp.Column) or expression.find(exp.Count)):
        raise MetricError("The expression must aggregate a column, for example sum(amount), or be count(*)")
    condition = _parse(m.filter, "filter", columns) if m.filter.strip() else None
    dims = list(dict.fromkeys(columns.real(d, "The dimension") for d in m.dimensions))
    taken = {d.lower() for d in dims}
    if m.name in taken or taken & set(GRAINS):
        raise MetricError(f"A dimension cannot have the name of the metric or of a time step ({', '.join(GRAINS)})")
    time = None
    if m.time_column:
        time = columns.real(m.time_column, "The time column")
        if not columns.types[time.lower()][1].startswith(("date", "timestamp")):
            raise MetricError(f"{time} is not a date or timestamp")
    out = m.model_copy(
        update={
            "description": m.description.strip(),
            "expression": expression.sql("duckdb"),
            "filter": condition.sql("duckdb") if condition is not None else "",
            "time_column": time,
            "dimensions": dims,
            "unit": m.unit.strip(),
        }
    )
    # Next to count(*) without GROUP BY, a column outside an aggregate is an error. No row is read.
    probe = exp.select(exp.Count(this=exp.Star()), expression.copy()).from_(_table(m.table)).where(exp.false())
    if condition is not None:
        probe = probe.where(exp.paren(condition.copy()))
    return out, probe.sql("duckdb")


def _date(text: str, what: str) -> exp.Expr:
    try:
        value = date.fromisoformat(text) if len(text) <= 10 else datetime.fromisoformat(text)
    except ValueError:
        raise MetricError(f"{what} must be a date like 2026-01-31") from None
    return exp.Literal.string(value.isoformat())


def compile_query(m: MetricIn, q: MetricQuery, params: Collection[str] = ()) -> str:
    """The SQL for a stored metric: one row per time step and combination of dimensions. A value that is ``$`` and one
    of ``params`` becomes that parameter, to be bound when the query runs."""

    def bound(v: Any) -> exp.Expr | None:
        return exp.Parameter(this=exp.var(v[1:])) if isinstance(v, str) and v[:1] == "$" and v[1:] in params else None

    def _day(text: str, what: str) -> exp.Expr:
        return bound(text) or _date(text, what)

    def _literal(v: Value) -> exp.Expr:
        return bound(v) or exp.convert(v)

    dims = {d.lower(): d for d in m.dimensions}

    def dimension(name: str) -> str:
        if name.lower() not in dims:
            allowed = ", ".join(m.dimensions) or "none"
            raise MetricError(f"{m.name} cannot be split or filtered by {name!r}. Its dimensions: {allowed}")
        return dims[name.lower()]

    if not m.time_column and (q.grain or q.since or q.until):
        raise MetricError(f"{m.name} has no time column; ask for it without grain, since and until")
    groups: list[tuple[str, exp.Expr]] = []
    if q.grain:
        step = exp.Anonymous(this="date_trunc", expressions=[exp.Literal.string(q.grain), _column(m.time_column or "")])
        groups.append((q.grain, step))
    groups += [(d, _column(d)) for d in dict.fromkeys(dimension(b) for b in q.by)]
    value = sqlglot.parse_one(m.expression, read="duckdb")
    out = exp.select(
        *(exp.alias_(e, name, quoted=True) for name, e in groups), exp.alias_(value, m.name, quoted=True)
    ).from_(_table(m.table))
    where: list[exp.Expr] = [sqlglot.parse_one(m.filter, read="duckdb")] if m.filter else []
    if q.since:
        where.append(exp.GTE(this=_column(m.time_column or ""), expression=_day(q.since, "since")))
    if q.until:
        where.append(exp.LT(this=_column(m.time_column or ""), expression=_day(q.until, "until")))
    for f in q.filters:
        col = _column(dimension(f.column))
        if isinstance(f.value, list) != (f.op == "in"):
            raise MetricError("Give a list of values with the operator 'in', and one value with the others")
        if isinstance(f.value, list):
            if not f.value:
                raise MetricError("Give at least one value with 'in'")
            where.append(exp.In(this=col, expressions=[_literal(v) for v in f.value]))
        else:
            where.append(COMPARE[f.op](this=col, expression=_literal(f.value)))
    if where:
        out = out.where(exp.and_(*where))
    if groups:
        out = out.group_by(*(exp.Literal.number(i) for i in range(1, len(groups) + 1)))
        by_time = [exp.Ordered(this=exp.Literal.number(1), desc=False)] if q.grain else []
        largest = exp.Ordered(this=exp.Literal.number(len(groups) + 1), desc=True, nulls_first=False)
        out = out.order_by(*by_time, largest)
    return out.sql("duckdb", pretty=True)


def content(row: MetricDef) -> dict[str, Any]:
    return {k: getattr(row, "table_name" if k == "table" else k) for k in FIELDS}


def definition(row: MetricDef) -> MetricIn:
    return MetricIn(**content(row))


def by_name(db: Session, name: str) -> MetricDef:
    row = db.scalar(select(MetricDef).where(MetricDef.name == name.strip().lower()))
    if row is None:
        known = ", ".join(db.scalars(select(MetricDef.name).order_by(MetricDef.name).limit(50))) or "none"
        raise LookupError(f"There is no metric {name!r}. Metrics: {known}")
    return row


def names_for_prompt(limit: int = 40) -> list[str]:
    """One line per metric for the assistant's instructions."""
    with session_scope() as db:
        rows = db.scalars(select(MetricDef).order_by(MetricDef.name).limit(limit)).all()
        return [f"{r.name}: {' '.join(r.description.split())[:150]}".rstrip(": ") for r in rows]


def everything(row: MetricDef) -> str:
    """A query that reads each column that the metric needs, to find out what a change to the table breaks."""
    m = definition(row)
    columns = [_column(c) for c in [*m.dimensions, *([m.time_column] if m.time_column else [])]]
    out = exp.select(sqlglot.parse_one(m.expression, read="duckdb"), *columns).from_(_table(m.table))
    if m.filter:
        out = out.where(sqlglot.parse_one(m.filter, read="duckdb"))
    return out.sql("duckdb")
