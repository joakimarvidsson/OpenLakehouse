from __future__ import annotations

from typing import Annotated, Any
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import oidc
from ..config import get_settings
from ..db import User, get_db, utcnow
from ..lakehouse import principals
from ..schemas import UserOut, user_out
from ..security import CurrentUser, audit, issue_token, revoke_sessions, verify_password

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
    sso = user is not None and (user.auth_source or "local") != "local"
    if user is None or user.disabled or sso or not verify_password(user.password_hash, body.password):
        audit(
            "auth.login",
            "denied",
            body.username,
            request.client.host if request.client else "",
            "single sign-on account" if sso else "invalid credentials or disabled user",
        )
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid username or password")
    user.last_login_at = utcnow()
    db.commit()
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


class LogoutOut(BaseModel):
    # Where the browser goes next to end the identity provider's session too (single sign-on users), if anywhere.
    end_session_url: str | None = None


@router.post("/logout", response_model=LogoutOut)
def logout(p: CurrentUser, request: Request, db: Annotated[Session, Depends(get_db)]) -> LogoutOut:
    """Sign out everywhere (ADR-0039): every session and notebook token of the caller stops working at once.
    API tokens are separate credentials and stay valid."""
    if p.scope != "session":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only an interactive session can sign out")
    user = db.get(User, p.id)
    assert user is not None
    revoke_sessions(user)
    db.commit()
    audit("auth.logout", "allowed", user.username, request.client.host if request.client else "")
    sso = (user.auth_source or "local") == "oidc" and oidc.enabled()
    return LogoutOut(end_session_url=oidc.end_session_url() if sso else None)


# ---- single sign-on (ADR-0032) ----------------------------------------------------------------------------------

FLOW_PATH = "/api/auth/oidc"


@router.get("/oidc/config")
def oidc_config() -> dict[str, Any]:
    """Public: whether the login page offers single sign-on, and its label."""
    return {"enabled": oidc.enabled(), "name": get_settings().oidc_display_name if oidc.enabled() else None}


def _to_login(error: str | None = None, token: str | None = None, next_path: str = "/") -> RedirectResponse:
    # The token travels in the fragment: never sent to a server, never in a Referer or access log.
    frag = f"sso_token={quote(token)}&next={quote(next_path)}" if token else f"sso_error={quote(error or 'failed')}"
    r = RedirectResponse(f"/login#{frag}", status_code=303)
    r.delete_cookie(oidc.FLOW_COOKIE, path=FLOW_PATH, secure=True, httponly=True, samesite="lax")
    r.headers["Cache-Control"] = "no-store"
    return r


@router.get("/oidc/login")
def oidc_login(request: Request, next: str = Query("/", max_length=2048)) -> RedirectResponse:  # noqa: A002
    if not oidc.enabled():
        raise HTTPException(404, "Single sign-on is not configured")
    try:
        url, cookie = oidc.start(next)
    except oidc.OidcError as e:
        audit("auth.sso", "error", None, request.client.host if request.client else "", e.detail[:500])
        return _to_login(e.public)
    r = RedirectResponse(url, status_code=303)
    r.set_cookie(
        oidc.FLOW_COOKIE, cookie, max_age=oidc.FLOW_TTL_S, path=FLOW_PATH, secure=True, httponly=True, samesite="lax"
    )
    r.headers["Cache-Control"] = "no-store"
    return r


@router.post("/oidc/backchannel-logout")
async def oidc_backchannel_logout(request: Request, db: Annotated[Session, Depends(get_db)]):
    """OpenID Connect back-channel logout (ADR-0039): the provider ends a user's sessions here when they sign out
    there (or an administrator ends them). Answers 200 with no body, or 400 per the specification."""
    from fastapi.responses import Response

    if not oidc.enabled():
        raise HTTPException(404, "Single sign-on is not configured")
    form = await request.form()
    token = form.get("logout_token")
    headers = {"Cache-Control": "no-store"}
    try:
        if not isinstance(token, str) or not token:
            raise oidc.OidcError("missing logout_token", "no logout_token")
        subject = oidc.validate_logout_token(token)
    except oidc.OidcError as e:
        audit("auth.sso.logout", "denied", None, request.client.host if request.client else "", e.detail[:500])
        body = {"error": "invalid_request", "error_description": e.public}
        return JSONResponse(body, status_code=400, headers=headers)
    user = db.scalar(select(User).where(User.external_id == subject))
    if user is not None:
        revoke_sessions(user)
        db.commit()
        audit("auth.sso.logout", "allowed", user.username, "", "back-channel logout from the identity provider")
    return Response(status_code=200, headers=headers)


@router.get("/oidc/callback")
def oidc_callback(
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    code: str | None = Query(None, max_length=4096),
    state: str | None = Query(None, max_length=512),
    error: str | None = Query(None, max_length=256),
) -> RedirectResponse:
    if not oidc.enabled():
        raise HTTPException(404, "Single sign-on is not configured")
    client = request.client.host if request.client else ""
    if error or not code or not state:
        audit("auth.sso", "denied", None, client, f"provider error: {(error or 'missing code')[:200]}")
        return _to_login("The identity provider did not complete the sign-in")
    try:
        ident, next_path = oidc.finish(code, state, request.cookies.get(oidc.FLOW_COOKIE))
    except oidc.OidcError as e:
        audit("auth.sso", "denied", None, client, e.detail[:500])
        return _to_login(e.public)
    user = db.scalar(select(User).where(User.external_id == ident.subject))
    created = False
    if user is None:
        clash = db.scalar(select(User).where(User.username == ident.username))
        if (
            clash is not None
            and clash.scim_active is not None
            and clash.external_id is None
            and (clash.auth_source or "") == "oidc"
        ):
            # Provisioned by the same identity provider over SCIM (ADR-0039): bind this identity on first sign-in.
            clash.external_id = ident.subject
            db.commit()
            audit("auth.sso.bind", "allowed", clash.username, client, "SCIM account bound to its SSO identity")
            user = clash
        elif clash is not None:
            # Never attach an SSO identity to an existing account by name (account takeover).
            audit("auth.sso", "denied", ident.username, client, "username belongs to another account")
            return _to_login("An account with this username already exists here; ask an administrator")
        else:
            user = User(
                username=ident.username,
                display_name=ident.display_name,
                password_hash="!sso",  # noqa: S106 — not a password: SSO users cannot log in with one
                role=ident.role,
                auth_source="oidc",
                external_id=ident.subject,
            )
            db.add(user)
            created = True
            audit("auth.sso.provision", "allowed", ident.username, client, f"role={ident.role}")
    if not created and user.disabled:
        audit("auth.sso", "denied", user.username, client, "disabled user")
        return _to_login("Your account is disabled in this workspace")
    elif not created:
        if user.role != ident.role:
            audit("auth.sso.role", "allowed", user.username, client, f"{user.role} -> {ident.role} (from provider)")
        role_changed = user.role != ident.role
        user.role, user.display_name = ident.role, ident.display_name
        if role_changed:
            db.commit()
            principals.access_changed(user.id, user.username, user.role)
    user.last_login_at = utcnow()
    db.commit()
    token, _ = issue_token(user)
    audit("auth.login", "allowed", user.username, client, "single sign-on")
    return _to_login(token=token, next_path=next_path)
