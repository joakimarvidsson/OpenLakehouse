"""Requests from connected apps (ADR-0052): the person who connected an agent reviews what it asked for."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy.orm import Session

from .. import actions
from ..db import get_db
from ..security import Principal, audit, require_session

router = APIRouter(prefix="/actions", tags=["assistant"])


class ActionOut(BaseModel):
    id: str
    kind: str
    client: str
    requester: str
    payload: dict[str, Any]
    reason: str
    status: str
    created_at: datetime
    expires_at: datetime
    decided_at: datetime | None
    result: dict[str, Any] | None


@router.get("", response_model=list[ActionOut])
def list_actions(
    p: Annotated[Principal, Depends(require_session("viewer"))],
    db: Annotated[Session, Depends(get_db)],
    status: Annotated[str | None, Query(pattern="^(pending|approved|rejected|failed|expired)$")] = None,
) -> list[ActionOut]:
    """Your requests from connected apps, newest first."""
    return [ActionOut(**actions.view(r)) for r in actions.list_for(p.id, db, status)]


def _own(request_id: str, p: Principal, db: Session):
    try:
        return actions.get_own(request_id, p.id, db)
    except LookupError:
        raise HTTPException(404, "Not found") from None


@router.post("/{request_id}/approve", response_model=ActionOut)
def approve(
    request_id: str,
    p: Annotated[Principal, Depends(require_session("engineer"))],
    db: Annotated[Session, Depends(get_db)],
) -> ActionOut:
    """Run the request now, as you (the normal route and its checks apply)."""
    row = _own(request_id, p, db)
    try:
        result = actions.approve(row, p, db)
    except ValueError as e:
        raise HTTPException(409, str(e)) from None
    except PermissionError as e:
        raise HTTPException(403, str(e)) from None
    audit(
        "action.approve",
        "ok" if row.status == "approved" else "failed",
        p.username,
        f"{row.kind} {row.id}",
        f"from {row.client}: {result}"[:500],
    )
    return ActionOut(**actions.view(row))


@router.post("/{request_id}/reject", response_model=ActionOut)
def reject(
    request_id: str,
    p: Annotated[Principal, Depends(require_session("viewer"))],
    db: Annotated[Session, Depends(get_db)],
) -> ActionOut:
    row = _own(request_id, p, db)
    try:
        actions.reject(row, db)
    except ValueError as e:
        raise HTTPException(409, str(e)) from None
    audit("action.reject", "ok", p.username, f"{row.kind} {row.id}", f"from {row.client}")
    return ActionOut(**actions.view(row))
