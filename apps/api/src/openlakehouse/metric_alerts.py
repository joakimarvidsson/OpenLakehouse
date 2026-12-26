"""Alerts on metrics (ADR-0097): on a schedule, compare a value of a metric with a limit, as the person who asked.

There is no model in this: the metric's definition gives the query, and the comparison is arithmetic. The result is
stored with the alert and shown on the home page and in the menu. Nothing is sent outside the platform.
"""

from __future__ import annotations

import logging
import math
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from typing import Any, Literal
from zoneinfo import ZoneInfo

import duckdb
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import select

from . import metric_defs
from .db import MetricAlert, User, session_scope, utcnow
from .metric_changes import ChangeQuery, Period, last_periods
from .security import Principal

log = logging.getLogger(__name__)

MAX_ALERTS = 50  # per person
WHY_ROWS = 3  # groups shown with an alert

_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="olh-alert")
_inflight: set[str] = set()
_lock = threading.Lock()


class AlertIn(BaseModel):
    metric: str = Field(min_length=1, max_length=63)
    measure: Literal["value", "change_pct"] = Field(
        "value", description="The value itself, or its change in percent from the period before"
    )
    period: Period | None = Field(None, description="The last complete one; everything without it")
    op: Literal["above", "below"]
    threshold: float = Field(allow_inf_nan=False)
    filters: list[metric_defs.MetricFilter] = Field(default_factory=list, max_length=20)
    cron: str = Field("0 7 * * *", min_length=9, max_length=128, description="5 fields, at most once an hour")
    timezone: str = Field("UTC", max_length=64)

    @model_validator(mode="after")
    def _compares_periods(self) -> AlertIn:
        if self.measure == "change_pct" and not self.period:
            raise ValueError("a change needs a period to compare with the one before")
        return self


def _number(out: dict[str, Any]) -> float | None:
    value = out["rows"][0][0] if out["rows"] else None
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError(f"{out['metric']} is not a number")
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{out['metric']} is not a number") from None
    return number if math.isfinite(number) else None


Query = Callable[[Principal, str, metric_defs.MetricQuery], dict[str, Any]]


def measure(p: Principal, a: AlertIn, today: date, query: Query | None = None) -> tuple[float | None, float | None]:
    """The value to show and the number to compare with the limit. None when there is no data to say it from."""
    from .routers import mcp

    query = query or mcp.query_metric

    def ask(since: date | None = None, until: date | None = None) -> float | None:
        q = metric_defs.MetricQuery(
            since=since.isoformat() if since else None, until=until.isoformat() if until else None, filters=a.filters
        )
        return _number(query(p, a.metric, q))

    if not a.period:
        value = ask()
        return value, value
    before, start, end = last_periods(today, a.period)
    value = ask(start, end)
    if a.measure == "value" or value is None:
        return value, value
    earlier = ask(before, start)
    return value, (value - earlier) / abs(earlier) * 100 if earlier else None


def explain(p: Principal, a: AlertIn, today: date) -> dict[str, Any] | None:
    """The groups that made the metric change since the period before, for an alert that reached its limit (ADR-0105).
    None when nothing tells more. An alert is an alert without it, so a problem here is only logged."""
    from .routers import mcp

    if not a.period:
        return None
    try:
        out = mcp.explain_metric(p, a.metric, ChangeQuery(period=a.period, filters=a.filters), today)
    except (LookupError, ValueError, TimeoutError, duckdb.Error):
        log.warning("could not explain metric alert on %s", a.metric, exc_info=True)
        return None
    if not out["dimensions"] or not out["change"]:
        return None
    first = out["dimensions"][0]
    rows = [r for r in first["rows"] if r["change"]][:WHY_ROWS]
    return {"by": first["by"], "change": out["change"], "change_pct": out["change_pct"], "rows": rows} if rows else None


def reached(a: AlertIn, compared: float) -> bool:
    return compared > a.threshold if a.op == "above" else compared < a.threshold


def definition(row: MetricAlert) -> AlertIn:
    return AlertIn(**{k: getattr(row, k) for k in AlertIn.model_fields})


def check(alert_id: str, now: datetime | None = None) -> None:
    """Look at the metric now and store what was found. Every problem ends up on the alert, where its owner sees it."""
    now = now or utcnow()
    with session_scope() as db:
        row = db.get(MetricAlert, alert_id)
        user = db.get(User, row.owner_id) if row else None
        if row is None:
            return
        a = definition(row)
        p = Principal(id=user.id, username=user.username, role=user.role) if user and not user.disabled else None
    value = compared = error = why = None
    today = now.astimezone(ZoneInfo(a.timezone)).date()
    try:
        if p is None or not p.has_role("analyst"):
            raise ValueError("its owner may no longer query data")
        value, compared = measure(p, a, today)
    except (LookupError, ValueError, TimeoutError) as e:
        error = str(e)
    except duckdb.Error as e:
        error = str(e).splitlines()[0]
    if error:
        state = "error"
    elif compared is None:
        state = "no_data"
    else:
        hit = reached(a, compared)
        state = "alert" if hit else "ok"
        why = explain(p, a, today) if hit and p else None
    with session_scope() as db:
        row = db.get(MetricAlert, alert_id)
        if row is None or definition(row) != a:  # deleted or changed meanwhile
            return
        if state != row.state:
            row.state, row.state_since = state, now
        row.why = why
        row.value, row.compared, row.error, row.checked_at = value, compared, error and error[:1000], now
        db.commit()


def _run(alert_id: str) -> None:
    try:
        check(alert_id)
    except Exception:  # noqa: BLE001 - one alert must not stop the others
        log.exception("could not check metric alert %s", alert_id)
    finally:
        with _lock:
            _inflight.discard(alert_id)


def fire_due_alerts(now: datetime | None = None) -> list[str]:
    """Called by the scheduler tick: queue every alert that is due and set its next time."""
    from .pipelines.cron import Cron

    now = now or utcnow()
    queued = []
    with session_scope() as db:
        for row in db.scalars(select(MetricAlert).where(MetricAlert.enabled, MetricAlert.next_check_at <= now)):
            row.next_check_at = Cron.parse(row.cron).next_after(now, row.timezone)
            with _lock:
                if row.id in _inflight:
                    continue
                _inflight.add(row.id)
            queued.append(row.id)
        db.commit()
    for i in queued:
        _pool.submit(_run, i)
    return queued
