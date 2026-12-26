"""How all metrics are doing (ADR-0108): the last complete period of each one, next to its own history.

There is no model in this. Each metric is one query, and the ones that are unusual come first, so that a person or the
assistant reads the few that matter.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import date, timedelta
from typing import Any, Literal

import duckdb

from . import metric_alerts, metric_goals
from .metric_changes import last_periods, number, signed
from .metric_defs import MetricIn
from .security import Principal

log = logging.getLogger(__name__)

Period = Literal["day", "week", "month", "quarter"]
MAX_METRICS = 30  # each one is a query


def review(
    p: Principal, metrics: Sequence[MetricIn], period: Period, today: date, query: metric_alerts.Query | None = None
) -> dict[str, Any]:
    """The value of each metric in the last complete period, how it changed, and whether that is unusual. A day is
    compared with the same day of the week before. A metric that cannot be read says why and stops no other."""
    before, start, end = last_periods(today, period)
    if period == "day":
        before = start - timedelta(weeks=1)
    timed = [m for m in metrics if m.time_column]
    rows = []
    for m in timed[:MAX_METRICS]:
        row: dict[str, Any] = {"metric": m.name, "unit": m.unit}
        try:
            found = metric_alerts.history(p, m.name, period, start, end, [], query)
        except (LookupError, ValueError, TimeoutError, duckdb.Error) as e:
            rows.append(row | {"error": str(e).splitlines()[0][:300]})
            continue
        now = metric_alerts.against_usual(found, start, period, metric_alerts.UNUSUAL)
        earlier = found.get(before)
        change = (now.value - earlier) / abs(earlier) * 100 if now.value is not None and earlier else None
        rows.append(
            row
            | {
                "value": now.value,
                "before": earlier,
                "change_pct": None if change is None else round(change, 1),
                "usual": now.usual,
                "unusual": now.compared is not None and now.compared > metric_alerts.UNUSUAL,
                "distance": now.compared,
            }
        )
    goals = []
    for m in [m for m in timed if m.goal][:MAX_METRICS]:
        try:
            goals.append(metric_goals.progress(p, m, today, query))
        except (LookupError, ValueError, TimeoutError, duckdb.Error) as e:
            log.info("no goal of %s: %s", m.name, e)  # its row in the review says why it cannot be read
    rows.sort(key=lambda r: (not r.get("unusual"), "error" in r, -(r.get("distance") or 0), r["metric"]))
    for r in rows:
        r.pop("distance", None)
    out = {
        "period": period,
        "since": start.isoformat(),
        "until": end.isoformat(),
        "before": before.isoformat(),
        "metrics": rows,
        "goals": goals,
        "without_time": [m.name for m in metrics if not m.time_column],
        "left_out": max(len(timed) - MAX_METRICS, 0),
    }
    return out | {"summary": summary(out)}


def summary(out: dict[str, Any]) -> str:
    """The result in words, for a small model to start from."""
    last = date.fromisoformat(out["until"]) - timedelta(days=1)
    when = out["since"] if out["since"] == last.isoformat() else f"{out['since']} to {last}"
    known = [r for r in out["metrics"] if "error" not in r]
    odd = [r for r in known if r["unusual"]]
    lines = [f"{len(known)} metrics for the last complete {out['period']} ({when}). Unusual: {len(odd)}."]
    for r in known:
        unit = f" {r['unit']}" if r["unit"] else ""
        line = f"{r['metric']}: {number(r['value'])}{unit}"
        if r["change_pct"] is not None:
            line += f", {signed(r['change_pct'], None)}% from {number(r['before'])} the {_before(out['period'])}"
        if r["unusual"]:
            line += f". UNUSUAL: usually {number(r['usual']['low'])} to {number(r['usual']['high'])}"
        elif r["usual"] is None and r["value"] is not None:
            line += ". Too little history to say what is usual"
        lines.append(line + ".")
    lines += [f"{r['metric']} could not be read: {r['error']}" for r in out["metrics"] if "error" in r]
    lines += [g["summary"] for g in out["goals"]]
    return "\n".join(lines)


def _before(period: str) -> str:
    return "same day of the week before" if period == "day" else f"{period} before"
