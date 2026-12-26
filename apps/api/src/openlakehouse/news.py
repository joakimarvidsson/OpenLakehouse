"""What is new in the data (ADR-0160): the newest value of the numbers that people follow, and what stands out about it.

A pipeline names a few numbers of its Gold tables, such as inflation in the USA. For each one this compares the newest
value with the one before, with a year before, and with the whole history: "the highest since March 2008". The most
unusual ones come first. There is no model in this, so the small ones get it right as well: they only pass it on.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Sequence
from datetime import date, timedelta
from itertools import pairwise
from typing import Any

from sqlalchemy.orm import Session

from . import loadable
from .db import session_scope
from .lakehouse.query import query_service
from .pipelines.base import Headline, Pipeline
from .pipelines.runner import runner

log = logging.getLogger(__name__)

Point = tuple[date, float]
Read = Callable[[str], Sequence[Sequence[Any]]]  # runs a query and gives its rows

ENOUGH = 8  # values, before anything can stand out
LONG = timedelta(days=365)  # a record of less time says little
MOVE = 0.95  # share of the earlier changes that were smaller
MAX_POINTS = 20_000

_cache: dict[tuple[str, str], list[dict[str, Any]]] = {}  # (pipeline, its last good run): news
_lock = threading.Lock()


def _query(h: Headline) -> str:
    # The newest first, so that a very long history loses its start. Written by plugins, never by people or models.
    return (
        f"SELECT CAST({h.period} AS DATE) AS period, CAST({h.value} AS DOUBLE) AS value FROM lakehouse.{h.table} "
        f"WHERE ({h.where}) AND {h.value} IS NOT NULL ORDER BY 1 DESC LIMIT {MAX_POINTS}"
    )


def _rows(sql: str) -> Sequence[Sequence[Any]]:
    """With the platform's own read access: who may see the result is decided by ``latest``."""
    return query_service().execute(sql, "read", MAX_POINTS).rows


def number(v: float, unit: str, change: bool = False, digits: int | None = None) -> str:
    """For people: 3.7%, 41.6 trillion USD. A change of a percentage is in points."""
    sign = "+" if change and v > 0 else ""
    size = abs(v)
    if unit == "%":
        digits = digits if digits is not None else 1 if size >= 1 or not v else 2
        return f"{sign}{v:.{digits}f}" + (" points" if change else "%")
    for limit, name in ((1e12, "trillion"), (1e9, "billion"), (1e6, "million")):
        if size >= limit:
            return f"{sign}{v / limit:,.{1 if size >= 100 * limit else 2}f} {name} {unit}".rstrip()
    if digits is None:
        digits = 0 if size >= 1000 or float(v).is_integer() else 1 if size >= 100 else 2
    return f"{sign}{v:,.{digits}f} {unit}".rstrip()


def _step(points: list[Point]) -> int:
    """How many days lie between two values, usually."""
    gaps = sorted((b[0] - a[0]).days for a, b in pairwise(points[-60:]))
    return gaps[len(gaps) // 2]


def when(d: date, step: int) -> str:
    if step > 300:
        return str(d.year)
    if step > 80:
        return f"the quarter to {d:%b %Y}"
    return f"{d:%b %Y}" if step > 25 else f"{d.day} {d:%b %Y}"


def _record(points: list[Point], at: int, sign: int) -> timedelta | None:
    """For how long no value was as high (``sign`` 1) or as low (-1) as this one. None: it is no record at all."""
    day, value = points[at]
    for i in range(at - 1, -1, -1):
        if sign * points[i][1] >= sign * value:
            return day - points[i][0] if i < at - 1 else None
    return day - points[0][0]


def describe(h: Headline, points: list[Point]) -> dict[str, Any] | None:
    """What the newest of the values, oldest first, says. None when there is too little to compare."""
    if len(points) < ENOUGH:
        return None

    def say(v: float) -> str:
        return number(v, h.unit, digits=h.digits)

    step = _step(points)
    (before_day, before), (day, value) = points[-2:]
    change = value - before
    year_ago = next((p for p in reversed(points) if p[0] <= day - LONG + timedelta(days=min(step // 2, 5))), None)
    if year_ago and (day - year_ago[0]).days > 365 + max(2 * step, 5):
        year_ago = None  # a gap in the data: that is no year
    notes, score = [], 0.0
    for sign, name in ((1, "highest"), (-1, "lowest")):
        lasted = _record(points, len(points) - 1, sign)
        if lasted is None or lasted < LONG:
            continue
        # Debt and prices are at a record nearly always. That is worth less than one after many quiet years.
        recent = range(max(1, len(points) - 1 - max(1, 5 * 365 // max(step, 1))), len(points) - 1)
        often = sum((_record(points, i, sign) or timedelta(0)) >= LONG for i in recent) / max(len(recent), 1)
        first = day - lasted
        if first == points[0][0]:
            notes.append(f"the {name} since the data starts in {first.year}")
        else:
            notes.append(f"the {name} since {when(first, step)}")
        score = max(score, (1 - often) * min(1.0, 0.5 + lasted.days / 7300))
    # Ten dollars were a lot for gold in 1970, so prices and amounts are compared by how much they changed in percent.
    relative = h.unit != "%" and min(v for _, v in points) > 0
    moves = [abs(b[1] - a[1]) / (a[1] if relative else 1) for a, b in pairwise(points)]
    past, now = moves[:-1], moves[-1]
    smaller = sum(x < now for x in past) / len(past)
    if len(past) >= 20 and smaller >= MOVE and change:
        notes.append(f"a bigger {'rise' if change > 0 else 'fall'} than {int(smaller * 100)}% of the changes before")
        score = max(score, (smaller - MOVE) / (1 - MOVE) * 0.5 + 0.5)
    text = f"{h.title}: {say(value)} ({when(day, step)}), {say(before)} before"
    if year_ago:
        text += f", {say(year_ago[1])} a year before"
    if notes:
        text += f". This is {' and '.join(notes)}"
    return {
        "title": h.title,
        "value": value,
        "shown": say(value),
        "unit": h.unit,
        "period": day.isoformat(),
        "when": when(day, step),
        "before": before,
        "change": change,
        "change_shown": number(change, h.unit, True, h.digits),
        "year_before": year_ago[1] if year_ago else None,
        "year_before_shown": say(year_ago[1]) if year_ago else None,
        "notes": notes,
        "score": round(score, 3),
        "table": h.table,
        "summary": f"{text}.",
        "recent": [v for _, v in points[-24:]],
    }


def loaded() -> bool:
    """Whether there can be any news: a pipeline with headlines has run."""
    try:
        with session_scope() as db:
            return any(p.headlines and loadable._last_good(db, p.name) for p in runner().pipelines.values())
    except Exception:  # only decides whether the assistant is offered a tool
        log.warning("could not see which data is loaded", exc_info=True)
        return False


def of_pipeline(p: Pipeline, read: Read) -> list[dict[str, Any]]:
    out = []
    for h in p.headlines:
        try:
            rows = read(_query(h))
            points = sorted((date.fromisoformat(str(d)[:10]), float(v)) for d, v in rows)
            if found := describe(h, points):
                out.append({"pipeline": p.name, **found})
        except Exception:  # one number that is missing must not hide the others
            log.warning("no news about %s", h.title, exc_info=True)
    return out


def latest(
    db: Session, seen: Callable[[set[str]], set[str]], topic: str = "", limit: int = 8, read: Read | None = None
) -> list[dict[str, Any]]:
    """News of every loaded pipeline, the most unusual first. ``seen`` gives those of some tables that the caller may
    read. The news of a run are calculated once, for everybody: nothing else changes these tables."""
    pipelines = [p for p in runner().pipelines.values() if p.headlines]
    may = seen({h.table for p in pipelines for h in p.headlines})
    news: list[dict[str, Any]] = []
    for p in pipelines:
        if not any(h.table in may for h in p.headlines) or (run := loadable._last_good(db, p.name)) is None:
            continue
        key = (p.name, run.id)
        with _lock:
            found = _cache.get(key)
        if found is None:
            found = of_pipeline(p, read or _rows)
            with _lock:
                for old in [k for k in _cache if k[0] == p.name]:
                    del _cache[old]
                _cache[key] = found
        news += [n for n in found if n["table"] in may]
    if topic:
        asked = set(loadable.words(topic))
        fits = [(len(asked & set(loadable.words(f"{n['title']} {n['pipeline'].replace('_', ' ')}"))), n) for n in news]
        best = max((f for f, _ in fits), default=0)
        news = [n for f, n in fits if f == best and f]
    return sorted(news, key=lambda n: (-n["score"], n["title"]))[:limit]
