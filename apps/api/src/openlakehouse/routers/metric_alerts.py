"""Alerts on metrics (ADR-0097). Each belongs to the person who made it, and is checked with that person's rights."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import agent_tasks, metric_defs
from .. import metric_alerts as ma
from ..db import MetricAlert, MetricDef, get_db
from ..security import Principal, Viewer, audit, require_session

router = APIRouter(prefix="/metric-alerts", tags=["metric alerts"])
DB = Annotated[Session, Depends(get_db)]
Person = Annotated[Principal, Depends(require_session("analyst"))]  # an app or a token cannot plant alerts


class AlertPatch(BaseModel):
    enabled: bool | None = None
    tell: bool | None = None  # also outside the platform, where an admin set that up (ADR-0202)


def _out(a: MetricAlert, units: dict[str, str]) -> dict[str, Any]:
    state = ("value", "compared", "usual", "why", "state", "state_since", "error", "checked_at")
    return {
        "id": a.id,
        **ma.definition(a).model_dump(),
        "unit": units.get(a.metric, ""),
        "enabled": a.enabled,
        "tell": a.tell,
        "next_check_at": a.next_check_at if a.enabled else None,
        **{k: getattr(a, k) for k in state},
    }


def _units(db: Session) -> dict[str, str]:
    return {name: unit for name, unit in db.execute(select(MetricDef.name, MetricDef.unit))}


def _mine(db: Session, p: Principal, alert_id: str) -> MetricAlert:
    a = db.get(MetricAlert, alert_id)
    if a is None or a.owner_id != p.id:
        raise HTTPException(404, "Not found")
    return a


def _first(cron: str, timezone: str) -> datetime:
    try:
        return agent_tasks.check_cron(cron, timezone, what="a metric can be checked")
    except ValueError as e:
        raise HTTPException(422, str(e)) from None


def _checked(db: Session, a: MetricAlert) -> dict[str, Any]:
    ma.check(a.id)
    db.expire_all()
    return _out(a, _units(db))


@router.get("")
def list_alerts(p: Viewer, db: DB) -> list[dict[str, Any]]:
    """The caller's alerts, those that reached their limit first."""
    rows = db.scalars(select(MetricAlert).where(MetricAlert.owner_id == p.id).order_by(MetricAlert.created_at)).all()
    units = _units(db)
    return [_out(a, units) for a in sorted(rows, key=lambda a: not (a.enabled and a.state == "alert"))]


@router.get("/active")
def active_alerts(p: Viewer, db: DB) -> dict[str, int]:
    """How many of the caller's alerts reached their limit, for the menu."""
    mine = (MetricAlert.owner_id == p.id, MetricAlert.enabled, MetricAlert.state == "alert")
    return {"count": db.scalar(select(func.count()).select_from(MetricAlert).where(*mine)) or 0}


@router.post("", status_code=201)
def create_alert(body: ma.AlertIn, p: Person, db: DB) -> dict[str, Any]:
    """Watch a metric. It is checked once right away, so that the answer shows what it says today."""
    first = _first(body.cron, body.timezone)
    try:
        row = metric_defs.by_name(db, body.metric)
        since = "2026-01-01" if body.period else None
        metric_defs.compile_query(
            metric_defs.definition(row), metric_defs.MetricQuery(since=since, filters=body.filters)
        )
    except LookupError as e:
        raise HTTPException(404, str(e)) from None
    except metric_defs.MetricError as e:
        raise HTTPException(422, str(e)) from None
    if (db.scalar(select(func.count()).where(MetricAlert.owner_id == p.id)) or 0) >= ma.MAX_ALERTS:
        raise HTTPException(409, f"You can have at most {ma.MAX_ALERTS} alerts; delete one first")
    values = {**body.model_dump(mode="json"), "metric": row.name, "cron": " ".join(body.cron.split())}
    a = MetricAlert(owner_id=p.id, next_check_at=first, **values)
    db.add(a)
    db.commit()
    audit("metric.alert.create", "allowed", p.username, a.id, f"{a.metric} {a.measure} {a.op} {a.threshold:g}")
    return _checked(db, a)


@router.post("/{alert_id}/check")
def check_alert(alert_id: str, p: Person, db: DB) -> dict[str, Any]:
    """Check now, without waiting for the schedule."""
    return _checked(db, _mine(db, p, alert_id))


@router.patch("/{alert_id}")
def update_alert(alert_id: str, body: AlertPatch, p: Person, db: DB) -> dict[str, Any]:
    """Pause an alert or start it again, or say whether it may be told outside the platform."""
    a = _mine(db, p, alert_id)
    if body.enabled and not a.enabled:
        a.next_check_at = _first(a.cron, a.timezone)
    a.enabled = a.enabled if body.enabled is None else body.enabled
    a.tell = a.tell if body.tell is None else body.tell
    db.commit()
    audit("metric.alert.update", "allowed", p.username, a.id, f"enabled={a.enabled} tell={a.tell}")
    return _out(a, _units(db))


@router.delete("/{alert_id}", status_code=204)
def delete_alert(alert_id: str, p: Person, db: DB) -> Response:
    db.delete(_mine(db, p, alert_id))
    db.commit()
    audit("metric.alert.delete", "allowed", p.username, alert_id)
    return Response(status_code=204)
