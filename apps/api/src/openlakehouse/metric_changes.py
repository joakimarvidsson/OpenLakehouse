"""Why a metric changed (ADR-0104): compare two periods, and find the groups that made the difference.

There is no model in this. The definition of the metric gives the queries, and the rest is arithmetic, so the assistant
only has to put the result into words. For a sum or a count, the changes of the groups add up to the whole change. For
an average or a ratio they do not, and the result says so.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from datetime import date, timedelta
from typing import Any, Literal

import sqlglot
from pydantic import BaseModel, Field
from sqlglot import exp

from . import metric_defs
from .metric_defs import MetricError, MetricFilter, MetricIn, MetricQuery

Period = Literal["day", "week", "month", "quarter", "year"]
Span = tuple[date, date]
Rows = Sequence[Sequence[Any]]
PERIODS = ("day", "week", "month", "quarter", "year")
_BEYOND = {"day": 1, "week": 7, "month": 32, "quarter": 93, "year": 367}  # from a start, this is in the next period
MAX_SPLITS = 10  # each one is a query
SHOWN = 5  # groups per split


class ChangeQuery(BaseModel):
    period: Period | None = Field(None, description="The last complete one, if since and until are not given")
    since: str | None = Field(None, max_length=32, description="First day of the period to explain, YYYY-MM-DD")
    until: str | None = Field(None, max_length=32, description="The day after its last, YYYY-MM-DD")
    compare: Literal["before", "year_before"] = Field("before", description="With the period before, or a year earlier")
    by: list[str] = Field(default_factory=list, max_length=MAX_SPLITS, description="Dimensions; all if empty")
    filters: list[MetricFilter] = Field(default_factory=list, max_length=20)


def start_of(day: date, period: str) -> date:
    """The first day of the period that ``day`` is in. Weeks start on Monday, as in ``date_trunc``."""
    if period == "day":
        return day
    if period == "week":
        return day - timedelta(days=day.weekday())
    month = {"month": day.month, "quarter": (day.month - 1) // 3 * 3 + 1, "year": 1}[period]
    return day.replace(month=month, day=1)


def next_start(day: date, period: str) -> date:
    return start_of(start_of(day, period) + timedelta(days=_BEYOND[period]), period)


def last_periods(today: date, period: str) -> tuple[date, date, date]:
    """Where the period before the last complete one starts, where the last complete one starts, and where it ends."""
    end = start_of(today, period)
    start = start_of(end - timedelta(days=1), period)
    return start_of(start - timedelta(days=1), period), start, end


def _day(text: str, what: str) -> date:
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        raise MetricError(f"{what} must be a date like 2026-01-31") from None


def _year_before(day: date) -> date:
    try:
        return day.replace(year=day.year - 1)
    except ValueError:  # 29 February
        return day.replace(year=day.year - 1, day=28)


def spans(q: ChangeQuery, today: date) -> tuple[Span, Span]:
    """The earlier and the later period, each with its first day and the day after its last."""
    if q.until and not q.since:
        raise MetricError("Give since together with until")
    if q.since:
        start = _day(q.since, "since")
        if q.until:
            end = _day(q.until, "until")
        else:
            end = next_start(start, q.period) if q.period else today + timedelta(days=1)
    else:
        _, start, end = last_periods(today, q.period or "month")
    if end <= start:
        raise MetricError("until must be after since; it is the day after the last one")
    if q.compare == "year_before":
        earlier = (_year_before(start), _year_before(end))
        if earlier[1] > start:
            raise MetricError("Compare at most one year with the year before")
        return earlier, (start, end)
    for period in PERIODS:  # a month with the month before, and its first ten days with the first ten of that one
        full = next_start(start, period)
        if start == start_of(start, period) and end <= full:
            before = start_of(start - timedelta(days=1), period)
            return (before, start if end == full else min(before + (end - start), start)), (start, end)
    return (start - (end - start), start), (start, end)


def adds_up(expression: str) -> bool:
    """Whether the values of the groups add up to the value of all rows."""

    def fits(e: exp.Expr) -> bool:
        if isinstance(e, exp.Paren | exp.Neg | exp.Filter):
            return fits(e.this)
        if isinstance(e, exp.Add | exp.Sub):
            return fits(e.left) and fits(e.right)
        if isinstance(e, exp.Mul):
            return (fits(e.left) and _constant(e.right)) or (_constant(e.left) and fits(e.right))
        if isinstance(e, exp.Div):
            return fits(e.left) and _constant(e.right)
        return isinstance(e, exp.Sum | exp.Count | exp.CountIf) and not isinstance(e.this, exp.Distinct)

    return fits(sqlglot.parse_one(expression, read="duckdb"))


def _constant(e: exp.Expr) -> bool:
    return isinstance(e, exp.Literal) and not e.is_string


def _sql(m: MetricIn, q: ChangeQuery, periods: tuple[Span, Span], by: str | None, sums: bool) -> str:
    """One row per group: its value, and its number of rows, in the earlier and the later period."""
    inner = metric_defs.compile_query(
        m,
        MetricQuery(by=[by] if by else [], filters=q.filters),
        spans=[(a.isoformat(), b.isoformat()) for a, b in periods],
    )

    def name(n: str) -> str:
        return exp.to_identifier(n, quoted=True).sql("duckdb")

    def value(column: str, span: int) -> str:
        return f"any_value({name(column)}) FILTER (WHERE {metric_defs.SPAN} = {span})"

    columns = ", ".join(
        [f"CAST({value(m.name, i)} AS DOUBLE) AS {n}" for i, n in enumerate(("before", "after"))]
        + [f"coalesce({value(metric_defs.ROWS, i)}, 0) AS rows_{n}" for i, n in enumerate(("before", "after"))]
    )
    grouped = f"SELECT {f'{name(by)} AS "group", ' if by else ''}{columns} FROM ({inner}) AS v"
    if not by:
        return grouped
    # A group of an average matters by how much it moved and by how many rows it has.
    weight = "coalesce(after, 0) - coalesce(before, 0)" if sums else "(after - before) * (rows_before + rows_after)"
    return (
        f"SELECT *, count(*) OVER () AS groups FROM ({grouped} GROUP BY 1) AS g "
        f'ORDER BY abs({weight}) DESC NULLS LAST, "group" LIMIT 50'
    )


def _range_sql(m: MetricIn) -> str:
    time = exp.column(exp.to_identifier(m.time_column, quoted=True))
    ends = [exp.cast(f(this=time.copy()), "DATE") for f in (exp.Min, exp.Max)]
    ns, table = m.table.split(".", 1)
    return exp.select(*ends).from_(exp.table_(table, db=ns, catalog=metric_defs.CATALOG_ALIAS)).sql("duckdb")


def _finite(v: Any) -> float | None:
    return None if v is None or not math.isfinite(float(v)) else round(float(v), 6)


def _change(before: float | None, after: float | None, sums: bool) -> float | None:
    if before is None and after is None:
        return None
    if not sums and (before is None or after is None):
        return None
    return round((after or 0) - (before or 0), 6)


def explain(m: MetricIn, q: ChangeQuery, today: date, run: Callable[[str], Rows]) -> dict[str, Any]:
    """Both values, and for each dimension the groups that changed the most. The dimension that tells the most comes
    first: the one with the group that differs the most from what it would be had every group changed alike."""
    if not m.time_column:
        raise MetricError(f"{m.name} has no time column, so there are no periods to compare")
    periods = earlier, later = spans(q, today)
    sums = adds_up(m.expression)
    total = run(_sql(m, q, periods, None, sums))[0]
    if not (total[2] or total[3]):
        first, last = run(_range_sql(m))[0]
        there = f"Its data runs from {str(first)[:10]} to {str(last)[:10]}" if first else "Its table has no rows"
        raise MetricError(f"{m.name} has no rows from {_dates(later)}, nor from {_dates(earlier)}. {there}")
    before, after = _finite(total[0]), _finite(total[1])
    change = _change(before, after, sums)
    fixed = {f.column.lower() for f in q.filters if f.op == "="}
    splits = q.by or [d for d in m.splits() if d.lower() not in fixed | {m.time_column.lower()}][:MAX_SPLITS]
    found = [_split(m, d, run(_sql(m, q, periods, d, sums)), (before, after, change), sums) for d in splits]
    if not q.by:
        found = [f for f in found if f["groups"] > 1]
    found.sort(key=lambda f: -f.pop("tells"))
    out = {
        "metric": m.name,
        "unit": m.unit,
        "description": m.description,
        "before": {"since": earlier[0].isoformat(), "until": earlier[1].isoformat(), "value": before},
        "after": {"since": later[0].isoformat(), "until": later[1].isoformat(), "value": after},
        "change": change,
        "change_pct": _pct(change, before),
        "adds_up": sums,
        "dimensions": found,
    }
    return out | {"summary": summary(out)}


def _pct(change: float | None, before: float | None) -> float | None:
    return round(change / abs(before) * 100, 1) if change is not None and before else None


def _split(
    m: MetricIn, by: str, rows: Rows, total: tuple[float | None, float | None, float | None], sums: bool
) -> dict[str, Any]:
    groups, tells = [], 0.0
    before, _, change = total
    counted = sum(r[3] + r[4] for r in rows) or 1
    for value, b, a, rows_before, rows_after, _n in rows:
        b, a = _finite(b), _finite(a)
        moved = _change(b, a, sums)
        groups.append({"value": value, "before": b, "after": a, "change": moved, "change_pct": _pct(moved, b)})
        if moved is None:
            continue
        if sums:
            alike = (b or 0) * (change or 0) / before if before else 0.0
            tells = max(tells, abs(moved - alike))
        else:
            tells = max(tells, abs(moved - (change or 0)) * (rows_before + rows_after) / counted)
    shown = groups[:SHOWN]
    out = {"by": by, "groups": rows[0][5] if rows else 0, "rows": shown, "tells": tells}
    if sums and change is not None and out["groups"] > len(shown):
        out["others"] = round(change - sum(g["change"] or 0 for g in shown), 6)
    return out


def _dates(span: Span) -> str:
    return f"{span[0]} to {span[1] - timedelta(days=1)}"


def number(v: float | None) -> str:
    if v is None:
        return "no value"
    return (f"{v:.2f}" if abs(v) >= 1 else f"{v:.4f}").rstrip("0").rstrip(".") if v else "0"


def signed(change: float | None, pct: float | None) -> str:
    if change is None:
        return "cannot be compared"
    share = "" if pct is None else f", {'+' if pct > 0 else ''}{number(pct)}%"
    return f"{'+' if change > 0 else ''}{number(change)}{share}"


def summary(out: dict[str, Any]) -> str:
    """The result in words, for a small model to start from."""
    b, a = out["before"], out["after"]
    unit = f" {out['unit']}" if out["unit"] else ""

    def dates(x: dict[str, Any]) -> str:
        return _dates((date.fromisoformat(x["since"]), date.fromisoformat(x["until"])))

    lines = [
        f"{out['metric']} was {number(a['value'])}{unit} from {dates(a)}, and {number(b['value'])}{unit} "
        f"from {dates(b)} ({signed(out['change'], out['change_pct'])})."
    ]
    for d in out["dimensions"][:3]:
        groups = [
            f"{'(none)' if g['value'] is None else g['value']} from {number(g['before'])} to {number(g['after'])} "
            f"({signed(g['change'], g['change_pct'])})"
            for g in d["rows"]
        ]
        others = (
            f"; the other {d['groups'] - len(d['rows'])} groups together {signed(d['others'], None)}"
            if "others" in d
            else ""
        )
        lines.append(f"By {d['by']}: {'; '.join(groups)}{others}.")
    if not out["dimensions"]:
        lines.append("It has no dimension that tells more.")
    elif not out["adds_up"]:
        lines.append("It is not a sum, so the changes of the groups do not add up to the whole change.")
    return "\n".join(lines)
