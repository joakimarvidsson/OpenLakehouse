from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import User, get_db
from ..schemas import UserOut, user_out
from ..security import CurrentUser, audit, issue_token, verify_password

router = APIRouter(prefix="/auth", tags=["auth"])


class LoginIn(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)


class LoginOut(BaseModel):
    access_token: str
    token_type: str = "bearer"  # noqa: S105 — OAuth token type, not a secret
    expires_in: int
    user: UserOut


@router.post("/login", response_model=LoginOut)
def login(body: LoginIn, request: Request, db: Annotated[Session, Depends(get_db)]) -> LoginOut:
    user = db.scalar(select(User).where(User.username == body.username))
    if user is None or user.disabled or not verify_password(user.password_hash, body.password):
        audit(
            "auth.login",
            "denied",
            body.username,
            request.client.host if request.client else "",
            "invalid credentials or disabled user",
        )
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid username or password")
    token, ttl = issue_token(user)
    audit("auth.login", "allowed", user.username)
    return LoginOut(access_token=token, expires_in=ttl, user=user_out(user))


@router.get("/me", response_model=UserOut)
def me(p: CurrentUser, db: Annotated[Session, Depends(get_db)]) -> UserOut:
    user = db.get(User, p.id)
    assert user is not None
    out = user_out(user)
    # Notebook tokens act with a capped role (ADR-0019): report the role this token actually has.
    return out.model_copy(update={"role": p.role}) if p.scope != "session" else out
