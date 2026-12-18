"""OAuth 2.1 endpoints for MCP clients (ADR-0051); the logic lives in ``openlakehouse.oauth``.

``wellknown`` is mounted at the root (``/.well-known/...``); ``router`` under ``/api`` (``/api/oauth/...``). The
authorization endpoint itself is the web page ``/oauth/authorize``: it calls ``GET /api/oauth/authorize`` to check
the request and show who is asking, and ``POST /api/oauth/authorize`` when the signed-in user allows or denies.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Annotated, Any
from urllib.parse import parse_qsl, urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel
from sqlalchemy.orm import Session

from .. import oauth
from ..db import User, get_db
from ..security import Principal, audit, require_session

wellknown = APIRouter(tags=["oauth"])
router = APIRouter(prefix="/oauth", tags=["oauth"])

_NO_STORE = {"Cache-Control": "no-store", "Pragma": "no-cache"}


def _enabled() -> None:
    if not oauth.enabled():
        raise HTTPException(404, "OAuth for MCP clients is disabled")


def _oauth_error(e: oauth.OAuthError) -> JSONResponse:
    return JSONResponse({"error": e.error, "error_description": e.description}, status_code=e.status, headers=_NO_STORE)


@wellknown.get("/.well-known/oauth-protected-resource/api/mcp", include_in_schema=False)
@wellknown.get("/.well-known/oauth-protected-resource", include_in_schema=False)
def protected_resource(request: Request) -> dict[str, Any]:
    _enabled()
    return oauth.protected_resource_metadata(request)


@wellknown.get("/.well-known/oauth-authorization-server", include_in_schema=False)
def authorization_server(request: Request) -> dict[str, Any]:
    _enabled()
    return oauth.authorization_server_metadata(request)


class ClientView(BaseModel):
    client_id: str
    client_name: str
    kind: str  # "metadata" (verified HTTPS client id) or "registered" (self-registered: name unverified)
    client_host: str
    redirect_uri: str
    redirect_host: str
    scope: str
    resource: str


class AuthorizeCheck(BaseModel):
    """Either a request to show on the consent page, or (``error_redirect``) where to send the browser."""

    request: ClientView | None = None
    error_redirect: str | None = None


def _view(req: oauth.AuthRequest) -> ClientView:
    target = urlsplit(req.redirect_uri)
    return ClientView(
        client_id=req.client.client_id,
        client_name=req.client.name,
        kind=req.client.kind,
        client_host=req.client.host,
        redirect_uri=req.redirect_uri,
        redirect_host=target.hostname or target.scheme,
        scope=req.scope,
        resource=req.resource,
    )


def _redirect_error(e: oauth.OAuthError, params: dict[str, Any], request: Request) -> str:
    state = params.get("state")
    return oauth.error_redirect(
        str(params["redirect_uri"]),
        e.error,
        e.description,
        None if state is None else str(state),
        oauth.issuer(request),
    )


@router.get("/authorize", response_model=AuthorizeCheck)
def check_authorization(
    request: Request,
    p: Annotated[Principal, Depends(require_session("viewer"))],
    db: Annotated[Session, Depends(get_db)],
) -> AuthorizeCheck:
    """Validate the authorization request in the query string for the consent page (signed-in users only)."""
    _enabled()
    params = dict(request.query_params)
    try:
        return AuthorizeCheck(request=_view(oauth.validate_authorization(params, request, db)))
    except oauth.OAuthError as e:
        if not e.redirectable:
            raise HTTPException(400, e.description) from None
        return AuthorizeCheck(error_redirect=_redirect_error(e, params, request))


class Decision(BaseModel):
    params: dict[str, str]
    approve: bool


class DecisionOut(BaseModel):
    redirect: str


@router.post("/authorize", response_model=DecisionOut)
def decide(
    body: Decision,
    request: Request,
    p: Annotated[Principal, Depends(require_session("viewer"))],
    db: Annotated[Session, Depends(get_db)],
) -> DecisionOut:
    """The signed-in user allows or denies; returns the client redirect (with a code, or ``access_denied``)."""
    _enabled()
    try:
        req = oauth.validate_authorization(body.params, request, db)
    except oauth.OAuthError as e:
        if not e.redirectable:
            raise HTTPException(400, e.description) from None
        return DecisionOut(redirect=_redirect_error(e, body.params, request))
    who = f"{req.client.name} ({req.client.client_id})"
    if not body.approve:
        audit("oauth.authorize", "denied", p.username, who, "user denied access")
        return DecisionOut(
            redirect=oauth.error_redirect(
                req.redirect_uri, "access_denied", "the user denied access", req.state, oauth.issuer(request)
            )
        )
    user = db.get(User, p.id)
    if user is None:  # service accounts cannot sign in interactively, so this is a user
        raise HTTPException(403, "Only users can connect apps")
    redirect = oauth.issue_code(req, user, oauth.issuer(request), db)
    audit("oauth.authorize", "allowed", p.username, who, f"scope {req.scope}; redirect {req.redirect_uri}")
    return DecisionOut(redirect=redirect)


async def _form(request: Request) -> dict[str, str]:
    if not request.headers.get("content-type", "").startswith("application/x-www-form-urlencoded"):
        raise oauth.OAuthError("invalid_request", "use application/x-www-form-urlencoded")
    raw = (await request.body()).decode("utf-8", "replace")
    pairs = parse_qsl(raw, keep_blank_values=True)
    names = [k for k, _ in pairs]
    if len(names) != len(set(names)):
        raise oauth.OAuthError("invalid_request", "repeated parameters")
    return dict(pairs)


@router.post("/token", include_in_schema=False)
async def token(request: Request) -> Response:
    _enabled()
    from ..db import session_scope

    form: dict[str, str] = {}
    try:
        form = await _form(request)
        grant_type = form.get("grant_type")
        with session_scope() as db:
            if grant_type == "authorization_code":
                out, username = oauth.exchange_code(form, request, db)
            elif grant_type == "refresh_token":
                out, username = oauth.refresh(form, db)
            else:
                raise oauth.OAuthError("unsupported_grant_type", "use authorization_code or refresh_token")
    except oauth.OAuthError as e:
        audit("oauth.token", "denied", None, form.get("client_id", "")[:200], e.description)
        return _oauth_error(e)
    audit("oauth.token", "issued", username, form.get("client_id", "")[:200], grant_type)
    return JSONResponse(out, headers=_NO_STORE)


@router.post("/revoke", include_in_schema=False)
async def revoke(request: Request) -> Response:
    _enabled()
    from ..db import session_scope

    try:
        form = await _form(request)
    except oauth.OAuthError as e:
        return _oauth_error(e)
    with session_scope() as db:
        grant = oauth.revoke_token(form.get("token", ""), db)
        if grant is not None:
            audit("oauth.revoke", "ok", None, f"{grant.client_name} ({grant.client_id})", "revoked by the client")
    return Response(status_code=200, headers=_NO_STORE)  # RFC 7009: same answer for unknown tokens


@router.post("/register", include_in_schema=False)
async def register(request: Request) -> Response:
    _enabled()
    from ..db import session_scope

    try:
        body = json.loads(await request.body())
    except (json.JSONDecodeError, UnicodeDecodeError):
        return _oauth_error(oauth.OAuthError("invalid_client_metadata", "expected a JSON object"))
    try:
        with session_scope() as db:
            row = oauth.register_client(body, db)
            out = {
                "client_id": row.client_id,
                "client_id_issued_at": int(row.created_at.timestamp()),
                "client_name": row.client_name,
                "redirect_uris": row.redirect_uris,
                "token_endpoint_auth_method": "none",
                "grant_types": ["authorization_code", "refresh_token"],
                "response_types": ["code"],
            }
    except oauth.OAuthError as e:
        return _oauth_error(e)
    audit("oauth.register", "ok", None, f"{out['client_name']} ({out['client_id']})", ", ".join(out["redirect_uris"]))
    return JSONResponse(out, status_code=201, headers=_NO_STORE)


class GrantOut(BaseModel):
    id: str
    client_id: str
    client_name: str
    scope: str
    created_at: datetime
    last_used_at: datetime | None


@router.get("/grants", response_model=list[GrantOut])
def list_grants(
    p: Annotated[Principal, Depends(require_session("viewer"))], db: Annotated[Session, Depends(get_db)]
) -> list[GrantOut]:
    """The apps the signed-in user has connected (Settings > Connected apps)."""
    return [
        GrantOut(
            id=g.id,
            client_id=g.client_id,
            client_name=g.client_name,
            scope=g.scope,
            created_at=g.created_at,
            last_used_at=g.last_used_at,
        )
        for g in oauth.grants_of(p.id, db)
    ]


@router.delete("/grants/{grant_id}", status_code=204)
def revoke_grant(
    grant_id: str,
    p: Annotated[Principal, Depends(require_session("viewer"))],
    db: Annotated[Session, Depends(get_db)],
) -> Response:
    from ..db import OAuthGrant

    g = db.get(OAuthGrant, grant_id)
    if g is None or g.user_id != p.id or g.revoked_at is not None:
        raise HTTPException(404, "Not found")
    g.revoked_at = oauth.now()
    db.commit()
    audit("oauth.revoke", "ok", p.username, f"{g.client_name} ({g.client_id})", "revoked by the user")
    return Response(status_code=204)
