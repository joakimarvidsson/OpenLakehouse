"""What comes next in any series of dates and values, such as the result of a query (ADR-0165).

The methods, the tests on the recent past and the range are those of the metrics (ADR-0109). Here it is not known how
often there is a value, so the dates say it.
"""

from __future__ import annotations

import math
import re
from calendar import monthrange
from collections.abc import Sequence
from datetime import date, datetime, timedelta
from itertools import pairwise
from typing import Any

from .metric_changes import number
from .metric_forecast import ENOUGH, predict

PAST = {"day": 182, "weekday": 130, "week": 104, "month": 120, "quarter": 60, "year": 60}  # values it looks back
AHEAD = {"day": 14, "weekday": 10, "week": 8, "month": 6, "quarter": 4, "year": 3}
NAMES = {"weekday": "working day"}
MONTHS = {"month": 1, "quarter": 3, "year": 12}
MAX_POINTS = 10_000
MAX_AHEAD = 60


class SeriesError(ValueError):
    """What is wrong with the series, for the person or the model that made the query."""


def _day(v: Any) -> date | None:
    """A date, also from a timestamp in text, 2026-11, 2026-Q3 or a year."""
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    if isinstance(v, bool):
        return None
    text = str(int(v)) if isinstance(v, float) and v.is_integer() else str(v).strip()
    if re.fullmatch(r"1[5-9]\d\d|20\d\d|2100", text):
        return date(int(text), 1, 1)
    if m := re.fullmatch(r"(\d{4})-?Q([1-4])", text):
        return date(int(m[1]), 3 * int(m[2]) - 2, 1)
    if re.fullmatch(r"\d{4}-\d\d", text):
        text += "-01"
    try:
        return date.fromisoformat(text[:10]) if re.match(r"\d{4}-\d\d-\d\d([ T]|$)", text) else None
    except ValueError:
        return None


def _value(v: Any) -> float | None:
    if v is None or isinstance(v, bool):
        return None
    try:
        out = float(v)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None


def pick(columns: Sequence[str], rows: Sequence[Sequence[Any]]) -> tuple[int, int]:
    """Which column has the dates, and which the values: the first ones that fit."""
    sample = rows[:50]

    def all_are(i: int, read: Any) -> bool:
        known = [r[i] for r in sample if r[i] is not None]
        return bool(known) and all(read(v) is not None for v in known)

    when = next((i for i in range(len(columns)) if all_are(i, _day)), None)
    if when is None:
        raise SeriesError("no column holds dates, months or years. Select the date first and the value second")
    what = next((i for i in range(len(columns)) if i != when and all_are(i, _value)), None)
    if what is None:
        raise SeriesError("no column holds numbers beside the dates. Select the date first and the value second")
    return when, what


def period_of(days: Sequence[date]) -> str:
    """How often there is a value."""
    gaps = sorted((b - a).days for a, b in pairwise(days[-60:]))
    usual = gaps[len(gaps) // 2]
    if usual <= 4:
        return "day" if any(d.weekday() >= 5 for d in days[-60:]) else "weekday"
    for limit, name in ((10, "week"), (45, "month"), (135, "quarter"), (550, "year")):
        if usual <= limit:
            return name
    raise SeriesError(f"there are {usual} days between the values, and a forecast needs one each year or more often")


def following(day: date, period: str, count: int, at_end: bool) -> date:
    """The date ``count`` periods later. ``at_end``: the values are on the last day of a month."""
    if period == "weekday":
        for _ in range(count):
            day += timedelta(days=3 if day.weekday() == 4 else 1)
        return day
    if period in MONTHS:
        months = day.year * 12 + day.month - 1 + MONTHS[period] * count
        year, month = months // 12, months % 12 + 1
        last = monthrange(year, month)[1]
        return date(year, month, last if at_end else min(day.day, last))
    return day + timedelta(days=count * (7 if period == "week" else 1))


def label(day: date, period: str) -> str:
    if period == "year":
        return str(day.year)
    if period == "quarter":
        return f"{day.year} Q{(day.month + 2) // 3}"
    return f"{day:%b %Y}" if period == "month" else day.isoformat()


def forecast(
    columns: Sequence[str], rows: Sequence[Sequence[Any]], periods: int | None = None, today: date | None = None
) -> dict[str, Any]:
    """The next values of a series, with a range and how far off such forecasts were."""
    if not rows:
        raise SeriesError("the query gives no rows")
    when, what = pick(columns, rows)
    found: dict[date, float] = {}
    for r in rows:
        day, value = _day(r[when]), _value(r[what])
        if day is None or value is None:
            continue
        if day in found:
            raise SeriesError(
                f"there are several values for {day}. Keep one series: filter on one country, item or kind, "
                f"or add the values up with GROUP BY {columns[when]}"
            )
        found[day] = value
    past = sorted(found.items())
    if len(past) < ENOUGH:
        raise SeriesError(f"there are {len(past)} values, and a forecast needs {ENOUGH}. Select more of the past")
    period = period_of([d for d, _ in past])
    past = past[-PAST[period] :]
    n, name = len(past), NAMES.get(period, period)
    h = periods or min(AHEAD[period], n // 2)
    if h > n // 2:
        raise SeriesError(f"with {n} values of the past, forecast at most {n // 2}")
    made = predict([v for _, v in past], h, period)
    newest = past[-1][0]
    at_end = all((d + timedelta(days=1)).day == 1 for d, _ in past[-12:])
    out: dict[str, Any] = {
        "date": columns[when],
        "value": columns[what],
        "period": name,
        "history": [[d.isoformat(), v] for d, v in past],
        "forecast": [
            {
                "date": (day := following(newest, period, i + 1, at_end)).isoformat(),
                "when": label(day, period),
                "value": round(value, 6),
                "low": round(low, 6),
                "high": round(high, 6),
            }
            for i, (value, low, high) in enumerate(made["values"])
        ],
        "method": made["method"],
        "off_by_pct": made["off_by_pct"],
    }
    # A sum over a month that is not over yet looks like a fall. Nothing in the rows says if it is a sum.
    not_over = today is not None and period not in ("day", "weekday") and _covers(newest, period, today)
    out["maybe_incomplete"] = label(newest, period) if not_over else None
    return out | {"summary": summary(out)}


def _covers(day: date, period: str, today: date) -> bool:
    if period == "week":
        return day <= today < day + timedelta(days=7)
    size = MONTHS[period]
    return (day.year * 12 + day.month - 1) // size == (today.year * 12 + today.month - 1) // size


def summary(out: dict[str, Any]) -> str:
    """The result in words, for a small model to start from."""
    last_day, last = out["history"][-1]
    lines = [
        f"Forecast of {out['value']} per {out['period']}, from {len(out['history'])} values up to {last_day}.",
        f"The last known value is {number(last)}.",
    ]
    lines += [
        f"{r['when']}: {number(r['value'])}, range {number(r['low'])} to {number(r['high'])}." for r in out["forecast"]
    ]
    if out["maybe_incomplete"]:
        lines.append(
            f"{out['maybe_incomplete']} is not over yet. If the values are sums or counts, leave it out of the query."
        )
    off = "" if out["off_by_pct"] is None else f" On the recent past it was off by {number(out['off_by_pct'])}%."
    lines.append(f"Method: {out['method']}.{off} It knows only the past values, not what is planned.")
    return "\n".join(lines)
