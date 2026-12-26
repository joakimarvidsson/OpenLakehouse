"""Metrics that are defined once (ADR-0096): an aggregate over one table, with the columns it may be split by.

People, the assistant and connected apps ask for a metric by name, and ``compile_query`` writes the SQL. So "revenue"
is the same number everywhere, and a small model does not have to write the SQL for it. Everything a definition or a
question brings in is parsed and written again from the parsed form; no text is pasted into a query.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from functools import partial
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
FIELDS = (
    "name",
    "description",
    "table",
    "expression",
    "filter",
    "time_column",
    "dimensions",
    "lookups",
    "unit",
    "goal",
)
FACTS, KEY = "facts", "key__"  # names in a query with lookups
SPAN, ROWS = "span__", "rows__"  # columns of a query that compares periods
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


class Lookup(BaseModel):
    """Another table with one row per key, such as customers, whose columns the metric can be split by (ADR-0103)."""

    table: str = Field(min_length=3, max_length=130, description="namespace.table with one row per key")
    on: str = Field(min_length=1, max_length=255, description="Column of the metric's own table that holds the key")
    key: str = Field("", max_length=255, description="The key column of the other table, if it has another name")
    columns: list[str] = Field(min_length=1, max_length=20, description="Its columns to split and filter by")


class Goal(BaseModel):
    """What the metric should reach in each period (ADR-0111)."""

    period: Literal["week", "month", "quarter", "year"]
    direction: Literal["at_least", "at_most"] = "at_least"
    value: float = Field(allow_inf_nan=False)


class MetricIn(BaseModel):
    name: str = Field(min_length=1, max_length=63, description="Lowercase letters, digits and underscores")
    description: str = Field("", max_length=1000, description="What it means, in the words people use")
    table: str = Field(min_length=3, max_length=130, description="namespace.table")
    expression: str = Field(min_length=1, max_length=2000, description="Aggregate SQL, e.g. sum(amount) / count(*)")
    filter: str = Field("", max_length=2000, description="Rows that count, as an SQL condition")
    time_column: str | None = Field(None, max_length=255)
    dimensions: list[str] = Field(default_factory=list, max_length=50, description="Columns to split and filter by")
    lookups: list[Lookup] = Field(
        default_factory=list, max_length=5, description="Only to split by columns of other tables"
    )
    unit: str = Field("", max_length=32)
    goal: Goal | None = Field(None, description="What it should reach in each period; needs a time column")

    def splits(self) -> list[str]:
        """Everything the metric can be split and filtered by."""
        return [*self.dimensions, *(c for x in self.lookups for c in x.columns)]


def wrong(e: ValidationError, name: str, known: Iterable[str] = ()) -> str:
    """What to correct in a proposed metric, so that a small model can."""
    absent = [str(x["loc"][0]) for x in e.errors() if x["type"] == "missing"]
    if absent:
        hint = "table is the namespace.table with the rows, expression is one aggregate such as sum(amount)"
        there = f". To change one that exists, use its name: {', '.join(list(known)[:20])}" if known else ""
        return f"{name} is a new metric and needs {' and '.join(absent)}: {hint}{there}"
    first = e.errors()[0]
    return f"{'.'.join(str(x) for x in first['loc'])}: {first['msg']}"


def refuse_copy(new: MetricIn, others: Iterable[MetricIn]) -> None:
    """No second metric for the same number. Asked for a goal on "website visits", a small model defined that instead of
    changing visits, and then two metrics say the same thing until somebody changes one of them."""
    for m in others:
        if (m.table, m.expression, m.filter) == (new.table, new.expression, new.filter):
            raise ValueError(
                f"{m.name} already measures exactly this. To change it, use the name {m.name} and only what changes"
            )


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

    table: str = "the table"
    other: bool = False  # the table of a lookup

    def real(self, name: str, what: str) -> str:
        found = self.types.get(name.lower())
        if found is None:
            known = ", ".join(n for n, _ in self._all())
            hint = "; for a column of another table, use lookups" if what == "The dimension" and not self.other else ""
            raise MetricError(f"{what} {name!r} is not a column of {self.table} ({known}){hint}")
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


def _of(tree: exp.Expr, source: str | None) -> exp.Expr:
    """A copy of the expression, with its columns written as columns of ``source`` if there is more than one table."""
    out = tree.copy()
    for c in out.find_all(exp.Column) if source else ():
        c.set("table", exp.to_identifier(source))
    return out


def _from(table: str, lookups: Sequence[Lookup], *selected: exp.Expr) -> exp.Select:
    """SELECT ... FROM the table and its lookups. Each lookup is grouped by its key first, so that no row of the table
    is counted twice, whatever the lookup holds. A row without a match keeps its value, with NULL to split by."""
    if not lookups:
        return exp.select(*selected).from_(_table(table))
    out = exp.select(*selected).from_(exp.alias_(_table(table), FACTS, table=True))
    for i, x in enumerate(lookups):
        own = [exp.alias_(exp.Anonymous(this="any_value", expressions=[_column(c)]), c, quoted=True) for c in x.columns]
        rows = exp.select(exp.alias_(_column(x.key), KEY), *own).from_(_table(x.table)).group_by(_column(x.key))
        same = exp.EQ(this=_of(_column(x.on), FACTS), expression=_of(exp.column(KEY), f"lookup_{i}"))
        out = out.join(rows.subquery(f"lookup_{i}"), on=same, join_type="left")
    return out


def _check_lookups(lookups: list[Lookup], columns: Columns, others: Mapping[str, Columns]) -> list[Lookup]:
    out = []
    for x in lookups:
        own = others[x.table]
        on = columns.real(x.on, "The lookup column")
        key = own.real(x.key or on, "The key")
        names = list(dict.fromkeys(own.real(c, "The dimension") for c in x.columns))
        out.append(Lookup(table=x.table, on=on, key=key, columns=names))
    return out


def repeated_key(x: Lookup) -> str:
    """A query that returns a key of the lookup that is there more than once, if there is one."""
    many = exp.GT(this=exp.Count(this=exp.Star()), expression=exp.Literal.number(1))
    known = exp.not_(exp.Is(this=_column(x.key), expression=exp.null()))
    out = exp.select(_column(x.key)).from_(_table(x.table)).where(known).group_by(_column(x.key)).having(many)
    return out.limit(1).sql("duckdb")


def check(m: MetricIn, columns: Columns, others: Mapping[str, Columns] | None = None) -> tuple[MetricIn, str]:
    """The definition as it is stored, and a query that fails when the expression is not an aggregate. ``others`` has
    the columns of each lookup table."""
    if not NAME.fullmatch(m.name):
        raise MetricError("A metric name starts with a letter and has lowercase letters, digits and underscores")
    expression = _parse(m.expression, "expression", columns)
    if not (expression.find(exp.Column) or expression.find(exp.Count)):
        raise MetricError("The expression must aggregate a column, for example sum(amount), or be count(*)")
    condition = _parse(m.filter, "filter", columns) if m.filter.strip() else None
    lookups = _check_lookups(m.lookups, columns, others or {})
    joined = [c for x in lookups for c in x.columns]
    looked_up = {c.lower() for c in joined}
    # Someone who gives back the dimensions they were shown also names those of the lookups.
    dims = list(dict.fromkeys(columns.real(d, "The dimension") for d in m.dimensions if d.lower() not in looked_up))
    taken = {d.lower() for d in dims} | looked_up
    if len(taken) != len(dims) + len(joined):
        raise MetricError("Two lookups have a dimension with the same name")
    if m.name in taken or taken & set(GRAINS):
        raise MetricError(f"A dimension cannot have the name of the metric or of a time step ({', '.join(GRAINS)})")
    time = None
    if m.time_column:
        time = columns.real(m.time_column, "The time column")
        if not columns.types[time.lower()][1].startswith(("date", "timestamp")):
            raise MetricError(f"{time} is not a date or timestamp")
    if m.goal and not time:
        raise MetricError("A goal for a period needs a time column")
    out = m.model_copy(
        update={
            "description": m.description.strip(),
            "expression": expression.sql("duckdb"),
            "filter": condition.sql("duckdb") if condition is not None else "",
            "time_column": time,
            "dimensions": dims,
            "lookups": lookups,
            "unit": m.unit.strip(),
        }
    )
    # Next to count(*) without GROUP BY, a column outside an aggregate is an error. No row is read.
    own = partial(_of, source=FACTS if lookups else None)
    probe = _from(m.table, lookups, exp.Count(this=exp.Star()), own(expression)).where(exp.false())
    if condition is not None:
        probe = probe.where(exp.paren(own(condition)))
    return out, probe.sql("duckdb")


def _date(text: str, what: str) -> exp.Expr:
    try:
        value = date.fromisoformat(text) if len(text) <= 10 else datetime.fromisoformat(text)
    except ValueError:
        raise MetricError(f"{what} must be a date like 2026-01-31") from None
    return exp.Literal.string(value.isoformat())


def compile_query(
    m: MetricIn, q: MetricQuery, params: Collection[str] = (), spans: Sequence[tuple[str, str]] = ()
) -> str:
    """The SQL for a stored metric: one row per time step and combination of dimensions. A value that is ``$`` and one
    of ``params`` becomes that parameter, to be bound when the query runs. With ``spans``, periods from a day up to
    another, there is a row for each of them too: ``SPAN`` is its place in the list, and ``ROWS`` counts its rows."""

    def bound(v: Any) -> exp.Expr | None:
        return exp.Parameter(this=exp.var(v[1:])) if isinstance(v, str) and v[:1] == "$" and v[1:] in params else None

    def _day(text: str, what: str) -> exp.Expr:
        return bound(text) or _date(text, what)

    def _literal(v: Value) -> exp.Expr:
        return bound(v) or exp.convert(v)

    dims = {d.lower(): d for d in m.splits()}

    def dimension(name: str) -> str:
        if name.lower() not in dims:
            allowed = ", ".join(m.splits()) or "none"
            raise MetricError(f"{m.name} cannot be split or filtered by {name!r}. Its dimensions: {allowed}")
        return dims[name.lower()]

    if not m.time_column and (q.grain or q.since or q.until):
        raise MetricError(f"{m.name} has no time column; ask for it without grain, since and until")
    asked = {dimension(name) for name in (*q.by, *(f.column for f in q.filters))}
    lookups = [x for x in m.lookups if asked & set(x.columns)]  # only the tables that this question needs
    place = {c: f"lookup_{i}" for i, x in enumerate(lookups) for c in x.columns}

    own = partial(_of, source=FACTS if lookups else None)

    def column(name: str) -> exp.Expr:
        return _of(_column(name), place[name]) if name in place else own(_column(name))

    def stored(sql: str) -> exp.Expr:
        return own(sqlglot.parse_one(sql, read="duckdb"))

    # The time column is one of the table, also when a lookup has a dimension of that name.
    time = own(_column(m.time_column or ""))
    groups: list[tuple[str, exp.Expr]] = []
    if q.grain:
        step = exp.Anonymous(this="date_trunc", expressions=[exp.Literal.string(q.grain), time.copy()])
        groups.append((q.grain, step))
    groups += [(d, column(d)) for d in dict.fromkeys(dimension(b) for b in q.by)]
    where: list[exp.Expr] = [stored(m.filter)] if m.filter else []
    values = [exp.alias_(stored(m.expression), m.name, quoted=True)]
    if spans:
        inside = [
            exp.and_(
                exp.GTE(this=time.copy(), expression=_date(a, "since")),
                exp.LT(this=time.copy(), expression=_date(b, "until")),
            )
            for a, b in spans
        ]
        case = exp.Case(ifs=[exp.If(this=c.copy(), true=exp.Literal.number(i)) for i, c in enumerate(inside)])
        groups.append((SPAN, case))
        values.append(exp.alias_(exp.Count(this=exp.Star()), ROWS, quoted=True))
        where.append(exp.paren(exp.or_(*inside)))
    shown = [exp.alias_(e, name, quoted=True) for name, e in groups]
    out = _from(m.table, lookups, *shown, *values)
    if q.since:
        where.append(exp.GTE(this=time.copy(), expression=_day(q.since, "since")))
    if q.until:
        where.append(exp.LT(this=time.copy(), expression=_day(q.until, "until")))
    for f in q.filters:
        col = column(dimension(f.column))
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


def for_model(m: MetricIn) -> dict[str, Any]:
    """A definition for the assistant and connected apps: ``dimensions`` has all of them, also those of lookups."""
    return m.model_dump() | {"dimensions": m.splits()}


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
    own = partial(_of, source=FACTS if m.lookups else None)
    out = _from(m.table, m.lookups, *(own(e) for e in (sqlglot.parse_one(m.expression, read="duckdb"), *columns)))
    if m.filter:
        out = out.where(own(sqlglot.parse_one(m.filter, read="duckdb")))
    return out.sql("duckdb")
