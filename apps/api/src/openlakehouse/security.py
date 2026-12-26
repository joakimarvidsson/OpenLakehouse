"""Authentication (password + JWT), role-based authorization, secret encryption, audit."""

from __future__ import annotations

import base64
import hashlib
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Annotated

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import VerificationError
from cryptography.fernet import Fernet
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from opentelemetry import trace
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import tokens
from .config import get_settings
from .db import AuditEvent, User, get_db, session_scope

log = logging.getLogger(__name__)

ROLES = ("viewer", "analyst", "engineer", "admin")
ROLE_RANK = {r: i for i, r in enumerate(ROLES)}

_hasher = PasswordHasher()
_bearer = HTTPBearer(auto_error=False)


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    try:
        return _hasher.verify(password_hash, password)
    except VerificationError:
        return False


def _fernet() -> Fernet:
    secret = get_settings().jwt_secret.get_secret_value().encode()
    key = hashlib.sha256(b"olh-secret-encryption:" + secret).digest()
    return Fernet(base64.urlsafe_b64encode(key))


def encrypt_secret(value: str) -> str:
    return _fernet().encrypt(value.encode()).decode()


def decrypt_secret(token: str) -> str:
    return _fernet().decrypt(token.encode()).decode()


# Notebook tokens (ADR-0019) are capped at this role: code in a notebook (written by any engineer) can never
# act as an admin, even when an admin runs or opens it.
NOTEBOOK_MAX_ROLE = "engineer"
NOTEBOOK_TOKEN_TYPE = "nb"  # noqa: S105 — token type marker, not a secret
# MLflow UI tokens (ADR-0022) live only in the HttpOnly ``olh_ml`` cookie of the ML origin and are accepted only
# by the nginx auth_request check of ``/mlflow/``; the API refuses them as bearer tokens.
ML_TOKEN_TYPE = "ml"  # noqa: S105 — token type marker, not a secret
_SCOPES = {NOTEBOOK_TOKEN_TYPE: "notebook", ML_TOKEN_TYPE: "mlflow"}
# MCP access tokens (ADR-0051) are bound to the MCP server (``aud``) and accepted only by /api/mcp.
MCP_TOKEN_TYPE = "mcp"  # noqa: S105 — token type marker, not a secret


@dataclass(frozen=True)
class Principal:
    id: str
    username: str
    role: str
    # "session": interactive login token; "notebook": short-lived token handed to notebook code.
    scope: str = "session"
    # Session epoch of the user when the token was issued (ADR-0039); scoped tokens inherit it.
    epoch: int = 0
    # OAuth scopes of an MCP access token (ADR-0051/0052), e.g. ("mcp", "mcp:write"); empty for other tokens.
    oauth_scopes: tuple[str, ...] = ()
    # The connected app an MCP access token was issued to (its name), for approval requests.
    client: str = ""
    # The OAuth grant behind an MCP access token, so "always allow" rules bind to that connection (ADR-0056).
    grant_id: str = ""
    # Whether restricted schemas that were shared with this person can be read (ADR-0110). Only where the person reads
    # for themselves: not in the assistant, connected apps, notebooks or API tokens.
    shares: bool = False

    def has_role(self, minimum: str) -> bool:
        return ROLE_RANK[self.role] >= ROLE_RANK[minimum]


def issue_token(user: User) -> tuple[str, int]:
    s = get_settings()
    now = datetime.now(UTC)
    payload = {
        "sub": user.id,
        "usr": user.username,
        "role": user.role,
        "sep": user.session_epoch or 0,
        "iat": now,
        "exp": now + timedelta(seconds=s.jwt_ttl_seconds),
        "iss": "openlakehouse",
    }
    return jwt.encode(payload, s.jwt_secret.get_secret_value(), algorithm="HS256"), s.jwt_ttl_seconds


def issue_notebook_token(p: Principal, ttl_seconds: int, purpose: str) -> str:
    """Short-lived token for notebook code acting as ``p`` (``typ=nb``; role capped at engineer on use)."""
    return issue_scoped_token(p, ttl_seconds, NOTEBOOK_TOKEN_TYPE, purpose)


def issue_scoped_token(p: Principal, ttl_seconds: int, typ: str, purpose: str) -> str:
    """Short-lived token of type ``typ`` (``nb`` notebook, ``ml`` MLflow UI) for ``p``."""
    s = get_settings()
    now = datetime.now(UTC)
    payload = {
        "sub": p.id,
        "usr": p.username,
        "role": p.role,
        "typ": typ,
        "pur": purpose,
        "sep": p.epoch,
        "iat": now,
        "exp": now + timedelta(seconds=ttl_seconds),
        "iss": "openlakehouse",
    }
    return jwt.encode(payload, s.jwt_secret.get_secret_value(), algorithm="HS256")


def session_revoked(user: User, claims: dict) -> bool:
    """True when the user signed out everywhere after the token was issued (ADR-0039): every sign-out bumps the
    user's session epoch, and a token carries the epoch it was issued in."""
    return int(claims.get("sep") or 0) != int(user.session_epoch or 0)


def revoke_sessions(user: User) -> None:
    """End every session and notebook token of ``user`` (the caller commits)."""
    user.session_epoch = int(user.session_epoch or 0) + 1
    user.sessions_revoked_at = datetime.now(UTC)


def _effective_role(role: str, scope: str) -> str:
    if scope == "notebook" and ROLE_RANK[role] > ROLE_RANK[NOTEBOOK_MAX_ROLE]:
        return NOTEBOOK_MAX_ROLE
    return role


def principal_from_token(token: str, db: Session) -> Principal | None:
    """Validate a token (session or notebook) and re-check the user; None when invalid/expired/disabled."""
    try:
        claims = jwt.decode(
            token, get_settings().jwt_secret.get_secret_value(), algorithms=["HS256"], issuer="openlakehouse"
        )
    except jwt.PyJWTError:
        return None
    if claims.get("typ") == MCP_TOKEN_TYPE:
        return None
    user = db.scalar(select(User).where(User.id == claims.get("sub")))
    if user is None or user.disabled or session_revoked(user, claims):
        return None
    scope = _SCOPES.get(claims.get("typ"), "session")
    return Principal(
        id=user.id,
        username=user.username,
        role=_effective_role(user.role, scope),
        scope=scope,
        epoch=int(user.session_epoch or 0),
    )


def audit(
    action: str,
    outcome: str,
    username: str | None = None,
    resource: str = "",
    detail: str | None = None,
    db: Session | None = None,
) -> None:
    """Append an audit record. Uses its own transaction so denials are recorded even on error."""
    own = db is None
    sess = session_scope() if own else db
    try:
        sess.add(AuditEvent(username=username, action=action, resource=resource[:512], outcome=outcome, detail=detail))
        sess.commit()
    except Exception:  # noqa: BLE001 — audit must never break the request path, but must be visible
        log.exception("failed to write audit event %s %s", action, resource)
        sess.rollback()
    finally:
        if own:
            sess.close()


def current_principal(
    request: Request,
    creds: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
    db: Annotated[Session, Depends(get_db)],
) -> Principal:
    if creds is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Not authenticated")
    if tokens.looks_like_api_token(creds.credentials):
        # API tokens (ADR-0024) are checked against the database on every request.
        p = tokens.resolve(creds.credentials, db)
        if p is None:
            audit("auth.token", "denied", resource=request.url.path, detail="invalid, revoked or expired API token")
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid or expired token")
        return _traced(p)
    try:
        claims = jwt.decode(
            creds.credentials,
            get_settings().jwt_secret.get_secret_value(),
            algorithms=["HS256"],
            issuer="openlakehouse",
        )
    except jwt.PyJWTError:
        audit("auth.token", "denied", resource=request.url.path, detail="invalid or expired token")
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid or expired token") from None
    if claims.get("typ") == ML_TOKEN_TYPE:
        audit("auth.token", "denied", claims.get("usr"), request.url.path, "MLflow UI token used as API token")
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid or expired token")
    if claims.get("typ") == MCP_TOKEN_TYPE:
        audit("auth.token", "denied", claims.get("usr"), request.url.path, "MCP access token used outside /api/mcp")
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid or expired token")
    # Re-check the user on every request so disabling a user or changing a role is immediate.
    user = db.scalar(select(User).where(User.id == claims["sub"]))
    if user is None or user.disabled:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "User disabled or removed")
    if session_revoked(user, claims):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Signed out; sign in again")
    scope = "notebook" if claims.get("typ") == NOTEBOOK_TOKEN_TYPE else "session"
    return _traced(
        Principal(
            id=user.id,
            username=user.username,
            role=_effective_role(user.role, scope),
            scope=scope,
            epoch=int(user.session_epoch or 0),
            shares=scope == "session",
        )
    )


def _traced(p: Principal) -> Principal:
    """Tag the request span with the caller's id and effective role (ADR-0038); a no-op without tracing."""
    sp = trace.get_current_span()
    if sp.is_recording():
        sp.set_attribute("enduser.id", str(p.id))
        sp.set_attribute("olh.role", p.role)
    return p


def require(minimum: str):
    """FastAPI dependency factory enforcing a minimum role."""

    def _dep(request: Request, p: Annotated[Principal, Depends(current_principal)]) -> Principal:
        if not p.has_role(minimum):
            audit(
                "authz",
                "denied",
                p.username,
                f"{request.method} {request.url.path}",
                f"requires role {minimum}, has {p.role}",
            )
            raise HTTPException(status.HTTP_403_FORBIDDEN, f"Requires role '{minimum}' or higher")
        return p

    return _dep


def require_session(minimum: str):
    """Like ``require`` but refuses notebook tokens: actions only a person in the workspace may take
    (opening notebook sessions, starting notebook runs), so notebook code cannot mint or extend tokens."""

    inner = require(minimum)

    def _dep(request: Request, p: Principal = Depends(inner)) -> Principal:  # noqa: B008
        if p.scope != "session":
            audit("authz", "denied", p.username, f"{request.method} {request.url.path}", "notebook token not allowed")
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Not allowed with a notebook token")
        return p

    return _dep


CurrentUser = Annotated[Principal, Depends(current_principal)]
Viewer = Annotated[Principal, Depends(require("viewer"))]
Analyst = Annotated[Principal, Depends(require("analyst"))]
Engineer = Annotated[Principal, Depends(require("engineer"))]
Admin = Annotated[Principal, Depends(require("admin"))]
