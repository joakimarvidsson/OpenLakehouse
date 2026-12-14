"""Service accounts and API tokens (M6 part 1, ADR-0024).

Engineers and admins create service accounts and tokens for scripts and integrations. A token's role may not exceed
the creator's role. The plaintext token is returned by the create call only; listings never include it. Creating,
listing and revoking tokens needs an interactive session (API tokens cannot manage tokens).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import tokens as tk
from ..db import ApiToken, ServiceAccount, User, get_db, new_id
from ..lakehouse import principals
from ..security import ROLES, Principal, audit, require_session

router = APIRouter(tags=["tokens"])

EngineerSession = Annotated[Principal, Depends(require_session("engineer"))]
_NAME = r"^[a-z][a-z0-9_-]{1,62}$"


class ServiceAccountIn(BaseModel):
    name: str = Field(pattern=_NAME)
    description: str = Field("", max_length=500)


class ServiceAccountOut(BaseModel):
    id: str
    name: str
    description: str
    owner: str
    created_at: datetime
    disabled: bool


class TokenIn(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    role: str
    expires_in_days: int | None = Field(None, ge=1, le=tk.MAX_EXPIRY_DAYS)


class TokenOut(BaseModel):
    id: str
    name: str
    role: str
    service_account: str
    service_account_id: str
    created_by: str
    created_at: datetime
    expires_at: datetime | None
    revoked_at: datetime | None
    last_used_at: datetime | None
    status: str


class TokenCreated(TokenOut):
    # The only response that carries the secret. It is not stored and cannot be retrieved again.
    token: str


def _owner_name(db: Session, user_id: str) -> str:
    u = db.get(User, user_id)
    return u.username if u else "(removed)"


def _token_out(db: Session, tok: ApiToken, sa: ServiceAccount, owner: User) -> TokenOut:
    return TokenOut(
        id=tok.id,
        name=tok.name,
        role=tok.role,
        service_account=sa.name,
        service_account_id=sa.id,
        created_by=owner.username,
        created_at=tok.created_at,
        expires_at=tok.expires_at,
        revoked_at=tok.revoked_at,
        last_used_at=tok.last_used_at,
        status=tk.status_of(tok, sa, owner),
    )


def _visible_account(db: Session, p: Principal, account_id: str) -> ServiceAccount:
    sa = db.get(ServiceAccount, account_id)
    if sa is None or (p.role != "admin" and sa.owner_id != p.id):
        raise HTTPException(404, "Service account not found")
    return sa


@router.post("/service-accounts", response_model=ServiceAccountOut, status_code=201)
def create_service_account(
    body: ServiceAccountIn, p: EngineerSession, db: Annotated[Session, Depends(get_db)]
) -> ServiceAccountOut:
    if db.scalar(select(ServiceAccount).where(ServiceAccount.name == body.name)) is not None:
        raise HTTPException(409, "Service account name already exists")
    sa = ServiceAccount(id=new_id(), name=body.name, description=body.description, owner_id=p.id)
    db.add(sa)
    db.commit()
    audit("service_account.create", "allowed", p.username, f"svc:{body.name}")
    return ServiceAccountOut(
        id=sa.id,
        name=sa.name,
        description=sa.description,
        owner=p.username,
        created_at=sa.created_at or datetime.now(UTC),
        disabled=False,
    )


@router.get("/service-accounts", response_model=list[ServiceAccountOut])
def list_service_accounts(p: EngineerSession, db: Annotated[Session, Depends(get_db)]) -> list[ServiceAccountOut]:
    stmt = select(ServiceAccount, User).join(User, User.id == ServiceAccount.owner_id)
    if p.role != "admin":
        stmt = stmt.where(ServiceAccount.owner_id == p.id)
    return [
        ServiceAccountOut(
            id=sa.id,
            name=sa.name,
            description=sa.description,
            owner=u.username,
            created_at=sa.created_at,
            disabled=sa.disabled,
        )
        for sa, u in db.execute(stmt.order_by(ServiceAccount.name)).all()
    ]


@router.delete("/service-accounts/{account_id}", status_code=204)
def disable_service_account(account_id: str, p: EngineerSession, db: Annotated[Session, Depends(get_db)]) -> Response:
    sa = _visible_account(db, p, account_id)
    now = datetime.now(UTC)
    for tok in db.scalars(select(ApiToken).where(ApiToken.service_account_id == sa.id)):
        if tok.revoked_at is None:
            tok.revoked_at, tok.revoked_by = now, p.username
    sa.disabled = True
    db.commit()
    principals.access_changed(sa.id, f"svc:{sa.name}", None)
    audit("service_account.disable", "allowed", p.username, f"svc:{sa.name}", "all tokens revoked")
    return Response(status_code=204)


@router.post("/service-accounts/{account_id}/tokens", response_model=TokenCreated, status_code=201)
def create_token(
    account_id: str, body: TokenIn, p: EngineerSession, db: Annotated[Session, Depends(get_db)]
) -> TokenCreated:
    sa = _visible_account(db, p, account_id)
    if sa.disabled:
        raise HTTPException(409, "Service account is disabled")
    if body.role not in ROLES:
        raise HTTPException(422, f"role must be one of {ROLES}")
    if tk.ROLE_RANK[body.role] > tk.ROLE_RANK[p.role]:
        audit("authz", "denied", p.username, "POST /api/service-accounts/tokens", f"role {body.role} above creator")
        raise HTTPException(403, f"A token cannot carry a role above your own ({p.role})")
    minted = tk.mint()
    now = datetime.now(UTC)
    tok = ApiToken(
        id=minted.token_id,
        service_account_id=sa.id,
        owner_id=p.id,
        name=body.name,
        role=body.role,
        salt=minted.salt,
        secret_hash=minted.secret_hash,
        created_at=now,
        expires_at=now + timedelta(days=body.expires_in_days) if body.expires_in_days else None,
    )
    db.add(tok)
    db.commit()
    audit(
        "token.create",
        "allowed",
        p.username,
        f"svc:{sa.name}/{tok.id}",
        f"role={tok.role} expires={tok.expires_at.isoformat() if tok.expires_at else 'never'}",
    )
    owner = db.get(User, p.id)
    return TokenCreated(**_token_out(db, tok, sa, owner).model_dump(), token=minted.plaintext)


@router.get("/tokens", response_model=list[TokenOut])
def list_tokens(p: EngineerSession, db: Annotated[Session, Depends(get_db)]) -> list[TokenOut]:
    rows = tk.list_visible(db, p.id, p.role == "admin")
    return [_token_out(db, tok, sa, owner) for tok, sa, owner in rows]


@router.delete("/tokens/{token_id}", status_code=204)
def revoke_token(token_id: str, p: EngineerSession, db: Annotated[Session, Depends(get_db)]) -> Response:
    tok = db.get(ApiToken, token_id)
    if tok is None or (p.role != "admin" and tok.owner_id != p.id):
        raise HTTPException(404, "Token not found")
    if tok.revoked_at is None:
        tok.revoked_at, tok.revoked_by = datetime.now(UTC), p.username
        db.commit()
        sa = db.get(ServiceAccount, tok.service_account_id)
        audit("token.revoke", "allowed", p.username, f"svc:{sa.name}/{tok.id}", f"role={tok.role}")
    return Response(status_code=204)
