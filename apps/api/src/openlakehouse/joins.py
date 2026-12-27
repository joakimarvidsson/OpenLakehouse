"""How tables fit together (ADR-0134).

A star schema is of use only to those who know which columns to join. The pipelines say so for the tables that they
build, also for tables of other pipelines, and a metric says so for the tables it looks columns up in. People see the
joins of a table on its page, and assistants with its columns, so nobody has to guess from names that look alike.
"""

from __future__ import annotations

import logging
import re
from collections import deque
from collections.abc import Callable, Collection, Iterable, Iterator
from dataclasses import dataclass
from typing import Any

import sqlglot
from sqlalchemy import select
from sqlglot import exp
from sqlglot.optimizer.scope import traverse_scope

from .db import MetricDef, session_scope
from .pipelines.base import Join
from .pipelines.runner import runner

log = logging.getLogger(__name__)


def _of_metrics() -> list[Join]:
    try:
        with session_scope() as db:
            return [
                Join(table, x["table"], x["on"], x["key"])
                for table, lookups in db.execute(select(MetricDef.table_name, MetricDef.lookups))
                for x in lookups or []
            ]
    except Exception:  # a hint is not worth a failed answer
        log.warning("could not read the joins of the metrics", exc_info=True)
        return []


def known() -> list[Join]:
    """Every join that a pipeline or a metric names, each one once."""
    out: dict[tuple[str, str, str, str], Join] = {}
    for j in [*(j for p in runner().pipelines.values() for j in p.joins), *_of_metrics()]:
        out.setdefault((j.table, j.column, j.to, j.to_column), j)
    return list(out.values())


def places(columns: Collection[str]) -> str | None:
    """How to join a table by distance, if its rows have a place (ADR-0185)."""
    if not {"latitude", "longitude"} <= {c.lower() for c in columns}:
        return None
    return (
        "Each row has a place. distance_km(a.latitude, a.longitude, b.latitude, b.longitude) gives the kilometers "
        "between two of them. To find what is near in another table with latitude and longitude, join it ON b.latitude "
        "BETWEEN a.latitude - 1 AND a.latitude + 1 (1 degree is 111 km), which is fast, and order by the distance."
    )


def of(ident: str, joins: Iterable[Join] | None = None) -> list[dict[str, Any]]:
    """The joins of a table, seen from it: ``column`` is its own. ``matches`` says how many rows of the other table
    one row of it can find. Those that lead to a dimension come first."""
    out = []
    for j in known() if joins is None else joins:
        if j.table == ident:
            out.append((0, j.column, j.to, j.to_column, "one"))
        if j.to == ident:
            out.append((1, j.to_column, j.table, j.column, "many"))
    return [
        {"column": column, "table": table, "table_column": other, "matches": matches}
        for _, column, table, other, matches in sorted(out)
    ]


def between(idents: Collection[str]) -> list[Join]:
    """The joins among some tables."""
    return [j for j in known() if j.table in idents and j.to in idents]


Column = tuple[str, str]  # "namespace.table", column


@dataclass(frozen=True)
class Doubtful:
    """A query compares two columns that hold different codes, although the tables do fit together."""

    left: str
    right: str
    path: tuple[Join, ...]  # how they fit
    instead: str = ""  # the condition that is right, where the two tables have columns with the same codes

    @property
    def tables(self) -> set[str]:
        if self.instead:
            return {c.rsplit(".", 1)[0] for c in (self.left, self.right)}
        return {t for j in self.path for t in (j.table, j.to)}


def _pairs(sql: str) -> Iterator[tuple[list[Column], Column]]:
    """The columns that a query joins on, with all that the left one can be. Only of tables, not of subqueries."""
    try:
        scopes = traverse_scope(sqlglot.parse_one(sql, read="duckdb"))
    except sqlglot.errors.SqlglotError:
        return
    for scope in scopes:
        tables = {a.lower(): f"{t.db}.{t.name}".lower() for a, t in scope.sources.items() if isinstance(t, exp.Table)}
        for eq in scope.find_all(exp.EQ):
            a, b = eq.this, eq.expression
            if isinstance(a, exp.Column) and isinstance(b, exp.Column):
                left, right = tables.get(a.table.lower()), tables.get(b.table.lower())
                if left and right and left != right:
                    yield [(left, a.name.lower())], (right, b.name.lower())
        before = [x for f in scope.find_all(exp.From) if (x := tables.get(f.this.alias_or_name.lower()))]
        for j in scope.expression.args.get("joins") or []:
            right = tables.get(j.this.alias_or_name.lower())
            for c in j.args.get("using") or []:
                if right:
                    yield [(t, c.name.lower()) for t in before], (right, c.name.lower())
            if right:
                before.append(right)


def _path(start: str, end: str, all_joins: list[Join]) -> tuple[Join, ...]:
    """The shortest way from one table to another."""
    seen, queue = {start}, deque([(start, ())])
    while queue:
        at, way = queue.popleft()
        if at == end:
            return way
        for j in all_joins:
            to = j.to if j.table == at else j.table if j.to == at else None
            if to and to not in seen:
                seen.add(to)
                queue.append((to, (*way, j)))
    return ()


def doubtful(sql: str, all_joins: list[Join] | None = None) -> Doubtful | None:
    """The first join of a query that contradicts the known ones. Columns that no join names are left alone, so a day
    or a year can be compared with any other."""
    pairs = list(_pairs(sql))
    if not pairs:
        return None
    every = known() if all_joins is None else all_joins
    same: dict[Column, set[Column]] = {}  # columns that hold the same codes, over any number of joins
    for j in every:
        a, b = (j.table, j.column), (j.to, j.to_column)
        group = same.get(a, {a}) | same.get(b, {b})
        for c in group:
            same[c] = group
    for lefts, right in pairs:
        left = next((x for x in lefts if x in same), None) or (lefts[0] if len(lefts) == 1 else None)
        if left is None or (left not in same and right not in same) or any(right in same.get(x, ()) for x in lefts):
            continue
        if way := _path(left[0], right[0], every):
            # Two columns with the same codes can be compared without the tables between them
            for (t, _), other in ((right, left), (left, right)):
                if column := next((c for x, c in sorted(same.get(other, ())) if x == t), None):
                    pair = (left, (t, column)) if t == right[0] else ((t, column), right)
                    return Doubtful(".".join(left), ".".join(right), way, " = ".join(".".join(c) for c in pair))
            return Doubtful(".".join(left), ".".join(right), way)
    return None


def note(d: Doubtful) -> str:
    """What to say about it to an assistant."""
    way = d.instead or " AND ".join(f"{j.table}.{j.column} = {j.to}.{j.to_column}" for j in d.path)
    way = f"The right join is: {way}" if d.instead else f"The right joins between these tables are: {way}"
    return (
        f"This join is probably wrong: {d.left} and {d.right} hold different codes, so rows are missing or belong to "
        f"something else. {way}. Correct the query and run it again"
    )


# Names of columns that say which year, month or day a row is of: market_year, month_end, changed_on.
PERIOD = re.compile(r"(?:^|_)(?:year|quarter|month|week|day|date|hour|month_end|period_start|on)$")


@dataclass(frozen=True)
class Mixed:
    """A query joins tables that have a row for each period, and does not say which period of one of them it wants."""

    table: str
    column: str
    other: str
    other_column: str


def mixed_periods(sql: str, columns: Callable[[str], Collection[str]]) -> Mixed | None:
    """The first table of a query whose rows of every year, or month, are joined to each row of another table
    (ADR-0139). ``columns`` gives the column names of a table, and nothing for one that is not known. A period that the
    query names anywhere is left alone, so that it can also be compared, sorted on or shown."""
    try:
        scopes = traverse_scope(sqlglot.parse_one(sql, read="duckdb"))
    except sqlglot.errors.SqlglotError:
        return None
    for scope in scopes:
        tables = {a.lower(): f"{t.db}.{t.name}".lower() for a, t in scope.sources.items() if isinstance(t, exp.Table)}
        joined = scope.expression.args.get("joins") or []
        if len(tables) < 2 or any(j.method for j in joined):  # a NATURAL join takes every column that both have
            continue
        periods = {
            alias: [c for c in columns(t) if PERIOD.search(c.lower())]
            for alias, t in tables.items()
            if not t.split(".")[1].startswith("dim_")
        }
        periods = {alias: found for alias, found in periods.items() if found}
        if len(periods) < 2:
            continue
        named = {(c.table.lower(), c.name.lower()) for c in scope.expression.find_all(exp.Column)}
        named |= {("", c.name.lower()) for j in joined for c in j.args.get("using") or []}
        for alias, found in periods.items():
            if not any((a, c.lower()) in named for a in (alias, "") for c in found):
                other = next(a for a in periods if a != alias)
                return Mixed(tables[alias], found[0], tables[other], periods[other][0])
    return None


def mixed_note(m: Mixed) -> str:
    """What to say about it to an assistant."""
    return (
        f"This query mixes periods: {m.table} has a row for each {m.column}, and the query does not say which one, so "
        f"the rows of every {m.column} are joined. Add {m.table}.{m.column} = {m.other}.{m.other_column} to the join, "
        "or a condition for the period that was asked for, and run it again"
    )
