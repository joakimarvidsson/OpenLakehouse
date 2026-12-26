"""How tables fit together (ADR-0134).

A star schema is of use only to those who know which columns to join. The pipelines say so for the tables that they
build, also for tables of other pipelines, and a metric says so for the tables it looks columns up in. People see the
joins of a table on its page, and assistants with its columns, so nobody has to guess from names that look alike.
"""

from __future__ import annotations

import logging
from collections.abc import Collection, Iterable
from typing import Any

from sqlalchemy import select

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
