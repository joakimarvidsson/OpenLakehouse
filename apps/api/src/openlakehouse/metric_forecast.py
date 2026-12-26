"""What a metric will probably be next (ADR-0109).

There is no language model in this, and nothing to train. A few simple methods each forecast the recent past from what
came before it. The one that was closest makes the forecast, and its errors there give the range. So a forecast always
comes with how far off it usually is, and a series that nothing predicts well says so.
"""

from __future__ import annotations

import math
import statistics
from collections.abc import Callable, Sequence
from datetime import date, timedelta
from typing import Any, Literal

from pydantic import BaseModel, Field

from . import metric_alerts
from .metric_changes import adds_up, next_start, number, start_of
from .metric_defs import MetricError, MetricFilter, MetricIn
from .security import Principal

Period = Literal["day", "week", "month", "quarter"]
PAST = {"day": 182, "week": 104, "month": 48, "quarter": 20}  # how many periods it looks back
AHEAD = {"day": 14, "week": 8, "month": 3, "quarter": 2}
SEASON = {"day": 7, "weekday": 5, "month": 12, "quarter": 4}  # periods after which the pattern repeats
ENOUGH = 10  # periods, below which there is nothing to test a method on
HELD = 0.9  # the part of the tested values that the range held
_BETTER = 0.95  # a less simple method must be this much closer

Method = Callable[[Sequence[float], int], list[float]]


class ForecastQuery(BaseModel):
    period: Period = Field("month", description="Forecast days, weeks, months or quarters")
    periods: int | None = Field(None, ge=1, le=60, description="How many, the current one first")
    filters: list[MetricFilter] = Field(default_factory=list, max_length=20)


def _last(v: Sequence[float], h: int) -> list[float]:
    return [v[-1]] * h


def _average(v: Sequence[float], h: int) -> list[float]:
    recent = v[-8:]
    return [math.fsum(recent) / len(recent)] * h


def _trend(v: Sequence[float], h: int) -> list[float]:
    """Exponential smoothing with a trend that fades out, so that a good week does not grow without end."""
    fade = 0.9
    best: tuple[float, float, float] | None = None
    for a in (0.1, 0.3, 0.6, 0.9):
        for b in (0.05, 0.3):
            level, slope, wrong = v[0], (v[min(4, len(v) - 1)] - v[0]) / min(4, len(v) - 1), 0.0
            for x in v[1:]:
                expected = level + fade * slope
                wrong += (x - expected) ** 2
                new = expected + a * (x - expected)
                slope = fade * slope + b * (new - level - fade * slope)
                level = new
            if best is None or wrong < best[0]:
                best = (wrong, level, slope)
    assert best
    out, level, slope = [], best[1], best[2]
    for _ in range(h):
        slope *= fade
        level += slope
        out.append(level)
    return out


def _season(s: int) -> Method:
    def same(v: Sequence[float], h: int) -> list[float]:
        """The middle of the last four of the same day of the week, or month of the year: one odd day changes little."""
        out = []
        for i in range(h):
            out.append(statistics.median(v[len(v) - s + i % s :: -s][:4]))
        return out

    return same


def _season_trend(s: int) -> Method:
    def both(v: Sequence[float], h: int) -> list[float]:
        """The trend of the values without their season, and the season added again."""
        usual: list[list[float]] = [[] for _ in range(s)]
        for i in range(s - 1, len(v)):  # against the average of the whole season around it
            middle = i - s // 2
            usual[middle % s].append(v[middle] - math.fsum(v[i - s + 1 : i + 1]) / s)
        season = [math.fsum(u[-4:]) / len(u[-4:]) for u in usual]
        level = _trend([x - season[i % s] for i, x in enumerate(v)], h)
        return [x + season[(len(v) + i) % s] for i, x in enumerate(level)]

    return both


def _methods(n: int, period: str) -> dict[str, tuple[int, Method]]:
    """The methods that fit this many values, the simplest first, each with the values it needs."""
    out: dict[str, tuple[int, Method]] = {
        "the last value": (1, _last),
        "the average of the last 8": (3, _average),
        "the trend": (5, _trend),
    }
    s = SEASON.get(period)
    if s and n >= 3 * s:
        same = {"month": "month of the year", "quarter": "quarter of the year"}.get(period, "day of the week")
        out[f"the same {same} before"] = (s, _season(s))
        out[f"the trend and the {same}"] = (2 * s, _season_trend(s))
    return out


def predict_sum(values: Sequence[float], h: int) -> tuple[float, float]:
    """The sum of the next ``h`` days, and how far off it may be: the errors of such sums on the recent past. When
    ``h`` is long for the history, shorter sums are tested, and the room grows with the length."""
    n = len(values)
    name = predict(values, min(h, n // 2), "day")["method"]
    method = _methods(n, "day")[name][1]
    size = min(h, max(n // 3, 1))
    last = n - size
    cuts = range(max(last - 20, _methods(n, "day")[name][0], n // 3), last + 1)
    off = sorted(abs(math.fsum(method(values[:c], size)) - math.fsum(values[c : c + size])) for c in cuts)
    room = off[min(math.ceil(HELD * (len(off) + 1)), len(off)) - 1] * h / size
    rest = math.fsum(method(values, h))
    return max(rest, 0.0) if min(values) >= 0 else rest, room


def predict(values: Sequence[float], h: int, period: str) -> dict[str, Any]:
    """The next ``h`` values with a range for each, the method, and how far off it was on the recent past."""
    n = len(values)
    methods = _methods(n, period)
    tests = range(n - min(n // 2, max(h + 7, 20)), n)
    best: tuple[float, str, Method, list[list[float]]] | None = None
    for name, (need, method) in methods.items():
        if tests[0] < need:
            continue
        errors: list[list[float]] = [[] for _ in range(h)]
        for cut in tests:
            for i, guess in enumerate(method(values[:cut], min(h, n - cut))):
                errors[i].append(abs(values[cut + i] - guess))
        every = [e for step in errors for e in step]
        score = math.fsum(every) / len(every)
        if best is None or score < best[0] * _BETTER:
            best = (score, name, method, errors)
    assert best  # the last value fits always
    score, name, method, errors = best
    floor = 0.0 if min(values) >= 0 else -math.inf  # a count is never below 0
    out, room = [], 0.0
    for i, guess in enumerate(method(values, h)):
        step = sorted(errors[i])
        held = step[min(math.ceil(HELD * (len(step) + 1)), len(step)) - 1] if step else 0.0
        # Further ahead there are fewer tests, or none. A range never gets narrower, and there it gets wider.
        room = max(room if len(step) >= 5 or not i else room * math.sqrt((i + 1) / i), held)
        guess = max(guess, floor)
        out.append((guess, max(guess - room, floor), guess + room))
    size = math.fsum(abs(values[i]) for i in tests) / len(tests)
    return {"method": name, "off_by_pct": round(score / size * 100, 1) if size else None, "values": out}


def _before(day: date, period: str, count: int) -> date:
    for _ in range(count):
        day = start_of(day - timedelta(days=1), period)
    return day


def forecast(
    p: Principal, m: MetricIn, q: ForecastQuery, today: date, query: metric_alerts.Query | None = None
) -> dict[str, Any]:
    if not m.time_column:
        raise MetricError(f"{m.name} has no time column, so there is no past to forecast from")
    now = start_of(today, q.period)
    since = _before(now, q.period, PAST[q.period])
    found = metric_alerts.history(p, m.name, q.period, now, now, q.filters, query, since=since)
    known = {d: v for d, v in found.items() if v is not None and d < now}
    sums = adds_up(m.expression)
    past: list[tuple[date, float]] = []
    day = min(known, default=now)
    while known and day <= max(known):
        # Without rows a sum is 0, and an average stays what it was.
        past.append((day, known.get(day, 0.0 if sums else past[-1][1] if past else 0.0)))
        day = next_start(day, q.period)
    if len(past) < ENOUGH:
        shorter = {"quarter": "months", "month": "weeks", "week": "days"}.get(q.period)
        raise MetricError(
            f"{m.name} has values for {len(past)} complete {q.period}s, and a forecast needs {ENOUGH}"
            + (f". Try {shorter}" if shorter else "")
        )
    h = q.periods or min(AHEAD[q.period], len(past) // 2)
    if h > len(past) // 2:
        raise MetricError(f"With {len(past)} {q.period}s of history, forecast at most {len(past) // 2}")
    made = predict([v for _, v in past], h, q.period)
    rows = []
    for value, low, high in made["values"]:
        end = next_start(day, q.period)
        rows.append(
            {
                "since": day.isoformat(),
                "until": end.isoformat(),
                "value": round(value, 6),
                "low": round(low, 6),
                "high": round(high, 6),
                "current": day == now,
            }
        )
        day = end
    out = {
        "metric": m.name,
        "unit": m.unit,
        "period": q.period,
        "history": [[d.isoformat(), v] for d, v in past],
        "forecast": rows,
        "total": round(math.fsum(r["value"] for r in rows), 6) if sums else None,
        "method": made["method"],
        "off_by_pct": made["off_by_pct"],
        "late": past[-1][0] < _before(now, q.period, 1),
    }
    return out | {"summary": summary(out)}


def summary(out: dict[str, Any]) -> str:
    """The result in words, for a small model to start from."""
    unit = f" {out['unit']}" if out["unit"] else ""
    last = out["history"][-1]
    lines = [f"Forecast of {out['metric']} per {out['period']}, from {len(out['history'])} {out['period']}s."]
    for r in out["forecast"]:
        end = (date.fromisoformat(r["until"]) - timedelta(days=1)).isoformat()
        when = r["since"] if end == r["since"] else f"{r['since']} to {end}"
        now = f" (the current {out['period']}, all of it)" if r["current"] else ""
        lines.append(f"{when}{now}: {number(r['value'])}{unit}, range {number(r['low'])} to {number(r['high'])}.")
    if out["total"] is not None and len(out["forecast"]) > 1:
        lines.append(f"Together: {number(out['total'])}{unit}.")
    lines.append(f"The last known {out['period']}, from {last[0]}, was {number(last[1])}{unit}.")
    if out["late"]:
        lines.append("There is no newer data than that, so the forecast starts right after it and not today.")
    off = "" if out["off_by_pct"] is None else f" On the recent past it was off by {number(out['off_by_pct'])}%."
    lines.append(f"Method: {out['method']}.{off} It knows only the past values, not what is planned.")
    return "\n".join(lines)
