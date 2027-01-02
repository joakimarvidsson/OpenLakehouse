"""Whether a metric will reach its goal (ADR-0111): the value so far in the current period, and where it will end.

The end of a sum or a count is what the complete days gave so far plus a forecast of the days that are left (ADR-0109).
For an average or a ratio it is the value so far, because the days do not add up. There is no model in this.
"""

from __future__ import annotations

import math
from datetime import date, timedelta
from typing import Any

from . import metric_alerts, metric_forecast
from .metric_changes import adds_up, next_start, number, start_of
from .metric_defs import MetricError, MetricIn, MetricQuery
from .security import Principal

BACK = 182  # days of history for the forecast
SAYS = {
    "reached": "Reached",
    "on_track": "On track",
    "close": "Could go either way",
    "behind": "Behind",
    "missed": "Missed",
    "unknown": "Too early to say",
}


def progress(p: Principal, m: MetricIn, today: date, query: metric_alerts.Query | None = None) -> dict[str, Any]:
    if m.goal is None or not m.time_column:
        raise MetricError(f"{m.name} has no goal")
    goal = m.goal
    start = start_of(today, goal.period)
    end = next_start(start, goal.period)
    sums = adds_up(m.expression)
    low = high = None
    if sums:
        first = min(start, today - timedelta(days=BACK))
        found = metric_alerts.history(p, m.name, "day", today, today, [], query, since=first)
        known = {d: v or 0.0 for d, v in found.items() if d < today}
        newest = max(known, default=None)
        so_far = math.fsum(v for d, v in known.items() if d >= start)
        expected = None
        # Two history windows cover 364 days. Allow the whole current calendar year
        # from its first observed day, without extending the look-ahead into last year's data.
        limit = max(2 * BACK, (end - start).days)
        if newest is not None and (end - newest).days <= limit:
            day, past = min(known), []
            while day <= newest:
                past.append(known.get(day, 0.0))
                day += timedelta(days=1)
            left = (end - day).days
            if left <= 0:
                expected = low = high = so_far
            elif len(past) >= metric_forecast.ENOUGH:
                rest, room = metric_forecast.predict_sum(past, left)
                expected, high = so_far + rest, so_far + rest + room
                low = so_far + (max(rest - room, 0.0) if min(past) >= 0 else rest - room)
    else:
        ask = query or _query()
        out = ask(p, m.name, MetricQuery(since=start.isoformat(), until=today.isoformat())) if today > start else None
        so_far = metric_alerts._number(out) if out else None
        expected = so_far
        newest = today - timedelta(days=1) if so_far is not None else None
    out = {
        "metric": m.name,
        "unit": m.unit,
        "period": goal.period,
        "direction": goal.direction,
        "goal": goal.value,
        "since": start.isoformat(),
        "until": end.isoformat(),
        "data_until": newest.isoformat() if newest else None,
        "so_far": _round(so_far),
        "expected": _round(expected),
        "low": _round(low),
        "high": _round(high),
        "status": _status(goal.direction, goal.value, so_far if sums else None, expected, low, high),
    }
    return out | {"summary": summary(out)}


def _query() -> metric_alerts.Query:
    from .routers import mcp

    return mcp.query_metric


def _round(v: float | None) -> float | None:
    return None if v is None else round(v, 6)


def _status(
    direction: str, goal: float, so_far: float | None, expected: float | None, low: float | None, high: float | None
) -> str:
    """``so_far`` only for a metric whose value grows with each day."""
    at_least = direction == "at_least"
    if so_far is not None and (so_far >= goal if at_least else so_far > goal):
        return "reached" if at_least else "missed"
    if expected is None:
        return "unknown"
    worst, best = (low, high) if at_least else (high, low)
    worst, best = expected if worst is None else worst, expected if best is None else best
    if worst >= goal if at_least else worst <= goal:
        return "on_track"
    return "close" if (best >= goal if at_least else best <= goal) else "behind"


def summary(out: dict[str, Any]) -> str:
    """One line in words, for a small model to start from."""
    unit = f" {out['unit']}" if out["unit"] else ""
    last = (date.fromisoformat(out["until"]) - timedelta(days=1)).isoformat()
    text = f"Goal of {out['metric']} for this {out['period']} ({out['since']} to {last}): "
    text += f"{'at least' if out['direction'] == 'at_least' else 'at most'} {number(out['goal'])}{unit}. "
    text += f"{SAYS[out['status']]}. So far {number(out['so_far'])}{unit}"
    if out["data_until"]:
        text += f", data until {out['data_until']}"
    if out["expected"] is not None:
        text += f". Expected at the end {number(out['expected'])}{unit}"
        if out["low"] is not None and out["low"] != out["high"]:
            text += f", range {number(out['low'])} to {number(out['high'])}"
    return text + "."
