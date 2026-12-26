"""Requests from connected apps (ADR-0052): the person who connected an agent reviews what it asked for."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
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


class ApproveIn(BaseModel):
    always_allow: bool = Field(False, description="Also approve the same pipeline run from this app from now on")


class RuleOut(BaseModel):
    id: str
    grant_id: str
    client: str
    kind: str
    match: dict[str, Any]
    created_at: datetime
    uses: int
    last_used_at: datetime | None


@router.get("/rules", response_model=list[RuleOut])
def list_rules(
    p: Annotated[Principal, Depends(require_session("viewer"))], db: Annotated[Session, Depends(get_db)]
) -> list[RuleOut]:
    """Your "always allow" rules (ADR-0056) for apps that are still connected."""
    return [RuleOut(**actions.rule_view(r)) for r in actions.list_rules(p.id, db)]


@router.delete("/rules/{rule_id}", status_code=204)
def delete_rule(
    rule_id: str, p: Annotated[Principal, Depends(require_session("viewer"))], db: Annotated[Session, Depends(get_db)]
) -> None:
    try:
        actions.delete_rule(rule_id, p.id, db)
    except LookupError:
        raise HTTPException(404, "Not found") from None
    audit("action.rule_delete", "ok", p.username, rule_id, None)


@router.get("/waiting")
def waiting(
    p: Annotated[Principal, Depends(require_session("viewer"))], db: Annotated[Session, Depends(get_db)]
) -> dict[str, int]:
    """How many requests wait for your approval, for the number in the menu."""
    return {"count": actions.waiting(p.id, db)}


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
    body: ApproveIn | None = None,
) -> ActionOut:
    """Run the request now, as you (the normal route and its checks apply). With ``always_allow``, the same
    pipeline run from the same app connection is approved at once from now on (ADR-0056)."""
    row = _own(request_id, p, db)
    if body and body.always_allow and (row.kind not in actions.RULE_KINDS or not row.grant_id):
        raise HTTPException(422, "Only pipeline runs requested by a connected app can be always allowed")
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
    if body and body.always_allow and row.status == "approved":
        try:
            rule = actions.add_rule(row, db)
        except ValueError as e:
            raise HTTPException(409, str(e)) from None
        audit("action.rule_add", "ok", p.username, rule.id, f"{row.client}: {rule.match}"[:500])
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
