"""Sums that count a row more than once, because a join repeats it (ADR-0231). Deaths by state, joined to a table of
counties for the population, are there once for each county: the sum is 254 times too high in Texas, and nothing in the
result shows it. Whether a join repeats rows is no guess: the joined table is asked for the most rows of one key."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any

import sqlglot
from sqlglot import exp

Describe = Callable[[str, str], list[dict[str, Any]]]
Run = Callable[[str], list[list[Any]]]
Owner = Callable[[exp.Column], str | None]


def _sources(select: exp.Select) -> dict[str, exp.Table]:
    """The tables of a query itself, not of its subqueries, by the name it uses for them."""
    start = select.args.get("from_") or select.args.get("from")
    joined = [
        j.this for j in select.args.get("joins") or [] if str(j.args.get("kind") or "").upper() not in ("SEMI", "ANTI")
    ]
    return {t.alias_or_name: t for t in [start and start.this, *joined] if isinstance(t, exp.Table) and t.db}


def _conditions(select: exp.Select) -> list[exp.Expression]:
    """All that must be true: the conditions of the joins and of WHERE, one by one."""
    found = [j.args.get("on") for j in select.args.get("joins") or []]
    if where := select.args.get("where"):
        found.append(where.this)
    return [part for c in found if c for part in (c.flatten() if isinstance(c, exp.And) else [c])]


def _own(select: exp.Select, nodes: Iterable[Any]) -> list[Any]:
    return [n for n in nodes if n.find_ancestor(exp.Select) is select]


def multiplied(sql: str, describe: Describe, run: Run) -> str:
    """What is wrong with the first sum over a table whose rows a join repeats. Empty: nothing."""
    try:
        tree = sqlglot.parse_one(sql, read="duckdb")
    except sqlglot.errors.SqlglotError:
        return ""
    for select in tree.find_all(exp.Select):
        sources = _sources(select)
        if len(sources) < 2:
            continue
        names = {alias: {c["name"].lower() for c in describe(t.db, t.name)} for alias, t in sources.items()}

        def owner(c: exp.Column, names: dict[str, set[str]] = names) -> str | None:
            having = [a for a, columns in names.items() if c.name.lower() in columns]
            return c.table if c.table in names else having[0] if not c.table and len(having) == 1 else None

        sums = [s for s in _own(select, select.find_all(exp.Sum)) if not s.find(exp.Distinct)]
        for total in [s for s in sums if not isinstance(s.parent, exp.Window)][:6]:
            of = {owner(c) for c in total.find_all(exp.Column)}
            if len(of) != 1 or None in of:
                continue  # price times amount needs both tables, and is right with a row for each
            ratio = total.find_ancestor(exp.Div)
            if ratio and {owner(c) for c in ratio.find_all(exp.Column)} == of:
                continue  # both sides are repeated alike
            table = str(of.pop())
            for other in sources:
                if other != table and (found := _repeats(select, sources, other, names[other], owner, run)):
                    keys, most = found
                    a, b = (f"lakehouse.{sources[x].db}.{sources[x].name}" for x in (table, other))
                    column = next(c.name for c in total.find_all(exp.Column))
                    what = f"for one {' and '.join(keys)}" if keys else "that are all joined to each row"
                    return (
                        f"{b} has up to {most:,} rows {what}. The join repeats each row of {a} that often, so "
                        f"{total.sql(dialect='duckdb')} counts it again and again and is far too high. Leave {b} out "
                        f"if you can. If you need it, add up {column} first, in a WITH query on {a} alone, add up {b} "
                        "in a second one, and join the two results"
                    )
    return ""


def _repeats(
    select: exp.Select, sources: dict[str, exp.Table], other: str, columns: set[str], owner: Owner, run: Run
) -> tuple[list[str], int] | None:
    """The columns by which a table is joined, and the most rows that it has for one value of them, if more than one."""
    keys: set[str] = set()
    only: list[str] = []
    for c in _conditions(select):
        owners = {owner(x) for x in c.find_all(exp.Column)}
        if other not in owners:
            if None in owners:
                return None
            continue
        if owners == {other}:
            if c.find(exp.Query):
                return None  # such as the newest year of another table
            only.append(_alone(c))
        elif isinstance(c, exp.EQ):
            keys |= {x.name.lower() for x in c.find_all(exp.Column) if owner(x) == other}
        else:
            return None  # a range can leave one row for each
    for j in select.args.get("joins") or []:
        keys |= {x.name.lower() for x in j.args.get("using") or []} & columns
    # A sum for each county is right, although the state has many of them.
    keys |= {x.name.lower() for g in _groups(select) for x in g.find_all(exp.Column) if owner(x) == other}
    ordered = sorted(keys)
    where = " AND ".join([*(f"({c})" for c in only), *(f'"{k}" IS NOT NULL' for k in ordered)])
    by = ", ".join(f'"{k}"' for k in ordered)
    t = sources[other]
    counted = f"SELECT count(*) AS n FROM lakehouse.{t.db}.{t.name}"  # noqa: S608
    counted += (f" WHERE {where}" if where else "") + (f" GROUP BY {by}" if by else "")
    rows = run(f"SELECT max(n) FROM ({counted})")  # noqa: S608
    most = int(rows[0][0] or 0) if rows else 0
    return (ordered, most) if most > 1 else None


def _groups(select: exp.Select) -> list[exp.Expression]:
    """What a query groups by. A number or a name can stand for a column of the result. ALL: each without a sum."""
    group = select.args.get("group")
    if not group:
        return []
    shown = [e for e in select.expressions if not e.find(exp.AggFunc)]
    if group.args.get("all"):
        return shown
    named = {e.alias.lower(): e for e in select.expressions if e.alias}
    found = []
    for g in group.expressions:
        if isinstance(g, exp.Literal) and str(g.this).isdigit() and 0 < int(g.this) <= len(select.expressions):
            found.append(select.expressions[int(g.this) - 1])
        else:
            found.append(named.get(g.name.lower(), g) if isinstance(g, exp.Column) and not g.table else g)
    return found


def _alone(condition: exp.Expression) -> str:
    """A condition without the name that the query uses for the table."""
    alone = condition.copy()
    for c in alone.find_all(exp.Column):
        c.set("table", None)
    return alone.sql(dialect="duckdb")
