"""How tables fit together (ADR-0134).

A star schema is of use only to those who know which columns to join. The pipelines say so for the tables that they
build, also for tables of other pipelines, and a metric says so for the tables it looks columns up in. People see the
joins of a table on its page, and assistants with its columns, so nobody has to guess from names that look alike.
"""

from __future__ import annotations

import logging
from collections import deque
from collections.abc import Collection, Iterable, Iterator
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

    @property
    def tables(self) -> set[str]:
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
            return Doubtful(".".join(left), ".".join(right), way)
    return None


def note(d: Doubtful) -> str:
    """What to say about it to an assistant."""
    way = " AND ".join(f"{j.table}.{j.column} = {j.to}.{j.to_column}" for j in d.path)
    return (
        f"This join is probably wrong: {d.left} and {d.right} hold different codes, so rows are missing or belong to "
        f"something else. The right joins between these tables are: {way}. Correct the query and run it again"
    )
