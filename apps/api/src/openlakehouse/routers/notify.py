"""Destinations outside the platform for failed runs and alerts (ADR-0202). Only admins see and change them."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ValidationError
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from .. import notify, oauth
from ..db import NotifyMessage, NotifyTarget, get_db, new_id, utcnow
from ..security import Analyst, Principal, Viewer, audit, require_session

router = APIRouter(prefix="/notify-targets", tags=["notifications"])
DB = Annotated[Session, Depends(get_db)]
Person = Annotated[Principal, Depends(require_session("admin"))]  # not an app or a token: it sends things outside
MAX_TARGETS = 20


class TargetOut(BaseModel):
    id: str
    name: str
    kind: str
    shown: str
    events: list[str]
    enabled: bool
    last_sent_at: datetime | None
    last_error: str | None
    created_by: str
    created_at: datetime


class TargetPatch(BaseModel):
    enabled: bool


def _out(t: NotifyTarget) -> TargetOut:
    return TargetOut(**{k: getattr(t, k) for k in TargetOut.model_fields})


def _get(db: Session, target_id: str) -> NotifyTarget:
    t = db.get(NotifyTarget, target_id)
    if t is None:
        raise HTTPException(404, "Not found")
    return t


@router.get("", response_model=list[TargetOut])
def list_targets(p: Person, db: DB) -> list[TargetOut]:
    return [_out(t) for t in db.scalars(select(NotifyTarget).order_by(NotifyTarget.name))]


@router.get("/for-alerts")
def alert_targets(p: Analyst, db: DB) -> list[str]:
    """The names of the destinations that alerts go to, for those who decide whether theirs may."""
    rows = db.scalars(select(NotifyTarget).where(NotifyTarget.enabled).order_by(NotifyTarget.name))
    return [t.name for t in rows if "alert" in t.events]


@router.get("/for-answers")
def answer_targets(p: Viewer, db: DB) -> list[str]:
    """The names of the destinations that hear of answers to scheduled questions."""
    rows = db.scalars(select(NotifyTarget).where(NotifyTarget.enabled).order_by(NotifyTarget.name))
    return [t.name for t in rows if "answer" in t.events]


@router.post("", response_model=TargetOut, status_code=201)
def create_target(body: dict[str, Any], request: Request, p: Person, db: DB) -> TargetOut:
    try:  # by hand: the usual answer to a wrong body repeats the body, and with it the secret
        t = notify.TargetIn.model_validate(body)
    except ValidationError as e:
        raise HTTPException(422, notify.problems(e)) from None
    names = db.scalars(select(NotifyTarget.name)).all()
    if t.name in names:
        raise HTTPException(409, f"There is a destination {t.name!r} already")
    if len(names) >= MAX_TARGETS:
        raise HTTPException(409, f"There can be at most {MAX_TARGETS} destinations; delete one first")
    sealed, shown = notify.seal(t)
    row = NotifyTarget(
        name=t.name,
        kind=t.kind,
        address_encrypted=sealed,
        shown=shown,
        origin=oauth.issuer(request)[:300],
        events=t.events,
        created_by=p.username,
    )
    db.add(row)
    db.commit()
    audit("notify.target.create", "allowed", p.username, t.name, f"{t.kind} {shown}: {', '.join(t.events)}")
    return _out(row)


@router.post("/{target_id}/test")
def test_target(target_id: str, p: Person, db: DB) -> dict[str, Any]:
    """Send a message now, so that nobody finds out on the day it matters."""
    t = _get(db, target_id)
    text = "Failed runs and alerts of OpenLakehouse will be told here."
    m = notify.Message(new_id(), "test", "OpenLakehouse can reach you", text, "/", utcnow(), t.origin)
    error = None
    try:
        notify.send(t.address_encrypted, m)
        t.last_sent_at = utcnow()
    except notify.SendError as e:
        error = str(e)
    t.last_error = error
    db.commit()
    audit("notify.target.test", "failed" if error else "allowed", p.username, t.name, error)
    return {"ok": error is None, "error": error}


@router.patch("/{target_id}", response_model=TargetOut)
def update_target(target_id: str, body: TargetPatch, p: Person, db: DB) -> TargetOut:
    """Pause a destination or start it again. What happened meanwhile is not told afterwards."""
    t = _get(db, target_id)
    if body.enabled and not t.enabled:
        t.since = utcnow()
        db.execute(delete(NotifyMessage).where(NotifyMessage.target_id == t.id, NotifyMessage.state == "pending"))
    t.enabled = body.enabled
    db.commit()
    audit("notify.target.update", "allowed", p.username, t.name, f"enabled={t.enabled}")
    return _out(t)


@router.delete("/{target_id}", status_code=204)
def delete_target(target_id: str, p: Person, db: DB) -> Response:
    t = _get(db, target_id)
    db.execute(delete(NotifyMessage).where(NotifyMessage.target_id == t.id))
    db.delete(t)
    db.commit()
    audit("notify.target.delete", "allowed", p.username, t.name)
    return Response(status_code=204)
