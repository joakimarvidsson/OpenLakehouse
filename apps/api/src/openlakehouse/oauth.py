"""OAuth 2.1 authorization server for MCP clients (ADR-0051).

The workspace is both the MCP resource server (``/api/mcp``) and its authorization server, so an agent in a desktop
app or IDE connects with the user's own sign-in (password or single sign-on) instead of a pasted API token:

* discovery: Protected Resource Metadata (RFC 9728) and Authorization Server Metadata (RFC 8414);
* clients: Client ID Metadata Documents (an HTTPS URL is the client id; preferred by MCP 2026-07-28) or Dynamic
  Client Registration (RFC 7591, kept for older clients); public clients only, so PKCE (S256) is mandatory;
* the user approves on the workspace's consent page (``/oauth/authorize``), which shows the client's name and where
  the code will be sent; nothing is approved without a signed-in person;
* access tokens are short JWTs of type ``mcp`` bound to the MCP resource (RFC 8707 ``aud``); the rest of the API
  refuses them. They name their grant, so revoking a grant (Settings > Connected apps), signing out everywhere,
  disabling the user or a role change takes effect on the next request;
* refresh tokens rotate on every use; presenting a used one revokes the grant (OAuth 2.1 reuse detection).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import json
import re
import secrets
import socket
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlencode, urlsplit, urlunsplit

import httpx
import jwt
from fastapi import Request
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .config import get_settings
from .db import OAuthClient, OAuthCode, OAuthGrant, User
from .security import Principal

TOKEN_TYPE = "mcp"  # noqa: S105 — token type marker, not a secret
SCOPE = "mcp"
WRITE_SCOPE = "mcp:write"  # request changes through MCP write tools, each approved by the user (ADR-0052)
IGNORED_SCOPES = {"offline_access"}  # refresh tokens are always issued; asking for them is harmless
MCP_PATH = "/api/mcp"
CODE_TTL = timedelta(minutes=2)
REFRESH_PREFIX = "olhr_"
DCR_PREFIX = "olhc_"
MAX_DCR_CLIENTS = 1000
MAX_REDIRECT_URIS = 10
MAX_METADATA_BYTES = 10_000
LOOPBACK_HOSTS = {"127.0.0.1", "[::1]", "localhost"}
_PKCE = re.compile(r"^[A-Za-z0-9\-._~]{43,128}$")
_SCHEME = re.compile(r"^[a-z][a-z0-9+.\-]*$")
_UNSAFE_SCHEMES = {"javascript", "data", "file", "vbscript", "blob", "about"}


class OAuthError(Exception):
    """An OAuth error (RFC 6749 section 5.2 / 4.1.2.1). ``redirectable`` is False for errors about the client or
    its redirect URI, which must be shown to the user and never sent to an unverified redirect URI."""

    def __init__(self, error: str, description: str, *, redirectable: bool = True, status: int = 400) -> None:
        super().__init__(description)
        self.error = error
        self.description = description
        self.redirectable = redirectable
        self.status = status


def now() -> datetime:
    return datetime.now(UTC)


def _aware(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


# --- URLs -------------------------------------------------------------------------------------------------------


def enabled() -> bool:
    s = get_settings()
    return bool(s.mcp_enabled and s.mcp_oauth_enabled)


def issuer(request: Request) -> str:
    """The workspace origin: ``OLH_PUBLIC_URL`` or, unset, the scheme and host the request came in on."""
    s = get_settings()
    if s.public_url:
        return s.public_url.rstrip("/")
    host = (request.headers.get("x-forwarded-host") or request.headers.get("host") or request.url.netloc).split(",")[0]
    return f"{request.url.scheme}://{host.strip()}"


def resource(request: Request) -> str:
    """The canonical URI of the MCP server (RFC 8707): tokens are issued for, and only accepted by, this URI."""
    return issuer(request) + MCP_PATH


def resource_metadata_url(request: Request) -> str:
    return issuer(request) + "/.well-known/oauth-protected-resource" + MCP_PATH


def canonical(uri: str) -> str:
    """Lower-case scheme and host, no trailing slash, so ``HTTPS://Host/api/mcp/`` equals ``https://host/api/mcp``."""
    parts = urlsplit(uri.strip())
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path.rstrip("/"), parts.query, ""))


def protected_resource_metadata(request: Request) -> dict[str, Any]:
    return {
        "resource": resource(request),
        "authorization_servers": [issuer(request)],
        "scopes_supported": [SCOPE],
        "bearer_methods_supported": ["header"],
        "resource_name": "OpenLakehouse",
        "resource_documentation": "https://github.com/joakimarvidsson/OpenLakehouse/blob/main/docs/mcp.md",
    }


def authorization_server_metadata(request: Request) -> dict[str, Any]:
    base = issuer(request)
    meta: dict[str, Any] = {
        "issuer": base,
        "authorization_endpoint": base + "/oauth/authorize",
        "token_endpoint": base + "/api/oauth/token",
        "revocation_endpoint": base + "/api/oauth/revoke",
        "response_types_supported": ["code"],
        "response_modes_supported": ["query"],
        "grant_types_supported": ["authorization_code", "refresh_token"],
        "token_endpoint_auth_methods_supported": ["none"],
        "revocation_endpoint_auth_methods_supported": ["none"],
        "code_challenge_methods_supported": ["S256"],
        "scopes_supported": supported_scopes(),
        "client_id_metadata_document_supported": True,
        "authorization_response_iss_parameter_supported": True,
        "service_documentation": "https://github.com/joakimarvidsson/OpenLakehouse/blob/main/docs/mcp.md",
    }
    if get_settings().mcp_oauth_registration_enabled:
        meta["registration_endpoint"] = base + "/api/oauth/register"
    return meta


def supported_scopes() -> list[str]:
    return [SCOPE, WRITE_SCOPE] if get_settings().mcp_write_tools else [SCOPE]


def challenge(request: Request, error: str | None = None) -> str:
    """``WWW-Authenticate`` for a 401 from /api/mcp: where to discover the authorization server (RFC 9728 5.1)."""
    parts = ['Bearer realm="openlakehouse"']
    if enabled():
        parts.append(f'resource_metadata="{resource_metadata_url(request)}"')
        parts.append(f'scope="{SCOPE}"')
    if error:
        parts.append(f'error="{error}"')
    return ", ".join(parts)


# --- Clients ----------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Client:
    client_id: str
    name: str
    redirect_uris: tuple[str, ...]
    kind: str  # "metadata" (Client ID Metadata Document) or "registered" (DCR)

    @property
    def host(self) -> str:
        if self.kind != "metadata":
            return ""
        return urlsplit(self.client_id).hostname or ""


_cache: dict[str, tuple[Client, float]] = {}
_cache_lock = threading.Lock()
_CACHE_MAX = 256


def clear_cache() -> None:
    with _cache_lock:
        _cache.clear()


def is_metadata_client_id(client_id: str) -> bool:
    return client_id.startswith("https://")


def _check_metadata_url(url: str) -> None:
    parts = urlsplit(url)
    if (
        parts.scheme != "https"
        or not parts.hostname
        or parts.username
        or parts.password
        or parts.fragment
        or parts.path in ("", "/")
        or any(seg in (".", "..") for seg in parts.path.split("/"))
        or len(url) > 512
    ):
        raise OAuthError("invalid_client", "client_id must be an HTTPS URL with a path", redirectable=False)
    allowed = [h.strip().lower().lstrip(".") for h in get_settings().mcp_oauth_client_hosts.split(",") if h.strip()]
    host = parts.hostname.lower()
    if allowed and not any(host == a or host.endswith("." + a) for a in allowed):
        raise OAuthError("invalid_client", f"clients from {host} are not allowed here", redirectable=False)


def _check_public_address(host: str, port: int) -> None:
    """Refuse to fetch from private, loopback, link-local or reserved addresses (server-side request forgery)."""
    if get_settings().mcp_oauth_allow_private_clients:
        return
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError:
        raise OAuthError("invalid_client", f"cannot resolve {host}", redirectable=False) from None
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if not ip.is_global:
            raise OAuthError("invalid_client", f"{host} is not a public address", redirectable=False)


def _max_age(cache_control: str | None) -> float:
    m = re.search(r"max-age=(\d+)", cache_control or "")
    age = int(m.group(1)) if m else 300
    if cache_control and "no-store" in cache_control:
        age = 0
    return float(min(max(age, 60), 3600))


def fetch_metadata_document(url: str) -> tuple[dict[str, Any], float]:
    """GET the client's metadata document; returns it with its cache lifetime. Patched in tests."""
    parts = urlsplit(url)
    _check_public_address(parts.hostname or "", parts.port or 443)
    try:
        with (
            httpx.Client(timeout=5.0, follow_redirects=False) as http,
            http.stream("GET", url, headers={"Accept": "application/json"}) as r,
        ):
            if r.status_code != 200:
                raise OAuthError("invalid_client", f"client metadata returned HTTP {r.status_code}", redirectable=False)
            body = b""
            for chunk in r.iter_bytes():
                body += chunk
                if len(body) > MAX_METADATA_BYTES:
                    raise OAuthError("invalid_client", "client metadata document is too large", redirectable=False)
            ttl = _max_age(r.headers.get("cache-control"))
    except httpx.HTTPError as e:
        raise OAuthError(
            "invalid_client", f"cannot fetch client metadata: {type(e).__name__}", redirectable=False
        ) from e
    try:
        doc = json.loads(body)
    except ValueError:
        raise OAuthError("invalid_client", "client metadata is not JSON", redirectable=False) from None
    return doc, ttl


def _valid_redirect_uri(uri: Any) -> bool:
    if not isinstance(uri, str) or not uri or len(uri) > 2048:
        return False
    parts = urlsplit(uri)
    if parts.fragment or not parts.scheme or not _SCHEME.match(parts.scheme) or parts.scheme in _UNSAFE_SCHEMES:
        return False
    if parts.scheme == "https":
        return bool(parts.hostname)
    if parts.scheme == "http":  # plain HTTP only back to the user's own machine (RFC 8252 section 7.3)
        return (parts.hostname or "") in {"127.0.0.1", "::1", "localhost"}
    return True  # a private-use scheme of a native app (RFC 8252 section 7.1)


def _parse_metadata(url: str, doc: Any) -> Client:
    if not isinstance(doc, dict):
        raise OAuthError("invalid_client", "client metadata must be a JSON object", redirectable=False)
    if doc.get("client_id") != url:
        raise OAuthError("invalid_client", "client metadata client_id does not match its URL", redirectable=False)
    name = doc.get("client_name")
    uris = doc.get("redirect_uris")
    if not isinstance(name, str) or not name.strip():
        raise OAuthError("invalid_client", "client metadata has no client_name", redirectable=False)
    if not isinstance(uris, list) or not uris or len(uris) > MAX_REDIRECT_URIS:
        raise OAuthError("invalid_client", "client metadata needs 1 to 10 redirect_uris", redirectable=False)
    if not all(_valid_redirect_uri(u) for u in uris):
        raise OAuthError("invalid_client", "client metadata has an unsafe redirect URI", redirectable=False)
    if doc.get("token_endpoint_auth_method", "none") != "none":
        raise OAuthError("invalid_client", "only public clients (token_endpoint_auth_method none)", redirectable=False)
    return Client(url, name.strip()[:100], tuple(uris), "metadata")


def resolve_client(client_id: str, db: Session) -> Client:
    if not client_id:
        raise OAuthError("invalid_request", "client_id is required", redirectable=False)
    if is_metadata_client_id(client_id):
        _check_metadata_url(client_id)
        with _cache_lock:
            hit = _cache.get(client_id)
        if hit and hit[1] > time.monotonic():
            return hit[0]
        doc, ttl = fetch_metadata_document(client_id)
        client = _parse_metadata(client_id, doc)
        with _cache_lock:
            if len(_cache) >= _CACHE_MAX:
                _cache.clear()
            _cache[client_id] = (client, time.monotonic() + ttl)
        return client
    row = db.get(OAuthClient, client_id) if client_id.startswith(DCR_PREFIX) else None
    if row is None:
        raise OAuthError("invalid_client", "unknown client_id", redirectable=False, status=401)
    return Client(row.client_id, row.client_name, tuple(row.redirect_uris), "registered")


def redirect_allowed(client: Client, redirect_uri: str) -> bool:
    """Exact match, except that a loopback redirect may use any port (RFC 8252 section 7.3)."""
    if redirect_uri in client.redirect_uris:
        return True
    want = urlsplit(redirect_uri)
    if want.scheme != "http" or (want.hostname or "") not in {"127.0.0.1", "::1", "localhost"}:
        return False
    for reg in client.redirect_uris:
        r = urlsplit(reg)
        if (r.scheme, r.hostname, r.path, r.query) == (want.scheme, want.hostname, want.path, want.query):
            return True
    return False


def register_client(body: Any, db: Session) -> OAuthClient:
    """Dynamic Client Registration (RFC 7591) for public clients."""
    if not get_settings().mcp_oauth_registration_enabled:
        raise OAuthError("invalid_request", "dynamic client registration is disabled", redirectable=False, status=404)
    if not isinstance(body, dict):
        raise OAuthError("invalid_client_metadata", "expected a JSON object", redirectable=False)
    uris = body.get("redirect_uris")
    if not isinstance(uris, list) or not uris or len(uris) > MAX_REDIRECT_URIS:
        raise OAuthError("invalid_redirect_uri", "1 to 10 redirect_uris are required", redirectable=False)
    if not all(_valid_redirect_uri(u) for u in uris):
        raise OAuthError("invalid_redirect_uri", "unsafe redirect URI", redirectable=False)
    if body.get("token_endpoint_auth_method", "none") != "none":
        raise OAuthError("invalid_client_metadata", "only public clients are supported", redirectable=False)
    grant_types = body.get("grant_types", ["authorization_code"])
    if not isinstance(grant_types, list) or not set(grant_types) <= {"authorization_code", "refresh_token"}:
        raise OAuthError("invalid_client_metadata", "unsupported grant_types", redirectable=False)
    if (db.scalar(select(func.count()).select_from(OAuthClient)) or 0) >= MAX_DCR_CLIENTS:
        raise OAuthError("invalid_request", "too many registered clients", redirectable=False, status=429)
    name = body.get("client_name")
    name = name.strip()[:100] if isinstance(name, str) and name.strip() else "Unnamed MCP client"
    row = OAuthClient(client_id=DCR_PREFIX + secrets.token_hex(16), client_name=name, redirect_uris=list(uris))
    db.add(row)
    db.commit()
    return row


# --- Authorization ----------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class AuthRequest:
    client: Client
    redirect_uri: str
    state: str | None
    code_challenge: str
    scope: str
    resource: str


def error_redirect(redirect_uri: str, error: str, description: str, state: str | None, iss: str) -> str:
    q = {"error": error, "error_description": description, "iss": iss}
    if state is not None:
        q["state"] = state
    return _append_query(redirect_uri, q)


def _append_query(uri: str, params: dict[str, str]) -> str:
    sep = "&" if urlsplit(uri).query else "?"
    return uri + sep + urlencode(params)


def validate_authorization(params: dict[str, Any], request: Request, db: Session) -> AuthRequest:
    """Check an authorization request. Client and redirect URI first: until both are verified, errors are shown
    to the user (``redirectable=False``); after that they go back to the client's redirect URI."""
    client = resolve_client(str(params.get("client_id") or ""), db)
    redirect_uri = str(params.get("redirect_uri") or "")
    if not redirect_uri or not redirect_allowed(client, redirect_uri):
        raise OAuthError("invalid_request", "redirect_uri is not registered for this client", redirectable=False)
    state = params.get("state")
    state = str(state)[:1024] if state is not None else None
    if params.get("response_type") != "code":
        raise OAuthError("unsupported_response_type", "response_type must be code")
    challenge_ = str(params.get("code_challenge") or "")
    if params.get("code_challenge_method") != "S256" or not _PKCE.match(challenge_):
        raise OAuthError("invalid_request", "PKCE with code_challenge_method S256 is required")
    requested = set(str(params.get("scope") or SCOPE).split()) - IGNORED_SCOPES
    if not requested <= set(supported_scopes()):
        raise OAuthError("invalid_scope", f"unknown scope; supported: {' '.join(supported_scopes())}")
    scope = " ".join(s for s in (SCOPE, WRITE_SCOPE) if s == SCOPE or s in requested)
    res = str(params.get("resource") or resource(request))
    if canonical(res) != canonical(resource(request)):
        raise OAuthError("invalid_target", "resource must be this workspace's MCP server")
    return AuthRequest(client, redirect_uri, state, challenge_, scope, resource(request))


def issue_code(req: AuthRequest, user: User, iss: str, db: Session) -> str:
    """Store a single-use code for ``user`` and return the redirect URI that carries it (with ``iss``, RFC 9207)."""
    code = secrets.token_urlsafe(32)
    db.add(
        OAuthCode(
            code_hash=_sha256(code),
            client_id=req.client.client_id,
            client_name=req.client.name,
            user_id=user.id,
            redirect_uri=req.redirect_uri,
            code_challenge=req.code_challenge,
            scope=req.scope,
            resource=req.resource,
            epoch=int(user.session_epoch or 0),
            expires_at=now() + CODE_TTL,
        )
    )
    db.commit()
    q = {"code": code, "iss": iss}
    if req.state is not None:
        q["state"] = req.state
    return _append_query(req.redirect_uri, q)


# --- Tokens -----------------------------------------------------------------------------------------------------


def _pkce_ok(verifier: str, challenge_: str) -> bool:
    if not _PKCE.match(verifier):
        return False
    digest = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode()
    return hmac.compare_digest(digest, challenge_)


def _access_token(grant: OAuthGrant, user: User) -> tuple[str, int]:
    s = get_settings()
    at = now()
    claims = {
        "sub": user.id,
        "usr": user.username,
        "typ": TOKEN_TYPE,
        "aud": grant.resource,
        "scope": grant.scope,
        "cid": grant.client_id,
        "gid": grant.id,
        "sep": int(user.session_epoch or 0),
        "iat": at,
        "exp": at + timedelta(seconds=s.mcp_oauth_access_ttl_s),
        "iss": "openlakehouse",
    }
    return jwt.encode(claims, s.jwt_secret.get_secret_value(), algorithm="HS256"), s.mcp_oauth_access_ttl_s


def _refresh_token(grant: OAuthGrant) -> str:
    secret = secrets.token_urlsafe(32)
    if grant.refresh_hash:
        grant.previous_refresh_hash = grant.refresh_hash
    grant.refresh_hash = _sha256(secret)
    return f"{REFRESH_PREFIX}{grant.id}_{secret}"


def _token_response(grant: OAuthGrant, user: User) -> dict[str, Any]:
    access, ttl = _access_token(grant, user)
    return {
        "access_token": access,
        "token_type": "Bearer",
        "expires_in": ttl,
        "refresh_token": _refresh_token(grant),
        "scope": grant.scope,
    }


def _active_user(db: Session, user_id: str) -> User | None:
    user = db.get(User, user_id)
    return None if user is None or user.disabled else user


def exchange_code(form: dict[str, str], request: Request, db: Session) -> tuple[dict[str, Any], str]:
    """``grant_type=authorization_code``: returns the token response and the user's name (for the audit log)."""
    code = form.get("code") or ""
    row = db.get(OAuthCode, _sha256(code)) if code else None
    if row is None:
        raise OAuthError("invalid_grant", "unknown or expired code")
    if row.used_at is not None:
        # A code presented twice was probably stolen: end whatever it already produced.
        if row.grant_id and (g := db.get(OAuthGrant, row.grant_id)) is not None and g.revoked_at is None:
            g.revoked_at = now()
        db.commit()
        raise OAuthError("invalid_grant", "code already used")
    row.used_at = now()
    db.commit()
    if _aware(row.expires_at) < now():
        raise OAuthError("invalid_grant", "code expired")
    if form.get("client_id") != row.client_id:
        raise OAuthError("invalid_grant", "code was issued to another client")
    if form.get("redirect_uri") != row.redirect_uri:
        raise OAuthError("invalid_grant", "redirect_uri does not match the authorization request")
    if not _pkce_ok(form.get("code_verifier") or "", row.code_challenge):
        raise OAuthError("invalid_grant", "PKCE verification failed")
    if form.get("resource") and canonical(form["resource"]) != canonical(row.resource):
        raise OAuthError("invalid_target", "resource does not match the authorization request")
    user = _active_user(db, row.user_id)
    if user is None or int(user.session_epoch or 0) != row.epoch:
        raise OAuthError("invalid_grant", "the user signed out or was disabled")
    grant = OAuthGrant(
        user_id=user.id,
        client_id=row.client_id,
        client_name=row.client_name,
        scope=row.scope,
        resource=row.resource,
        epoch=row.epoch,
        refresh_hash="",
        expires_at=now() + timedelta(days=get_settings().mcp_oauth_refresh_ttl_days),
        last_used_at=now(),
    )
    db.add(grant)
    db.flush()
    row.grant_id = grant.id
    out = _token_response(grant, user)
    db.commit()
    return out, user.username


def _split_refresh(token: str) -> tuple[str, str] | None:
    if not token.startswith(REFRESH_PREFIX):
        return None
    gid, sep, secret = token[len(REFRESH_PREFIX) :].partition("_")
    return (gid, secret) if sep and len(gid) == 32 and secret else None


def refresh(form: dict[str, str], db: Session) -> tuple[dict[str, Any], str]:
    """``grant_type=refresh_token`` with rotation; a reused refresh token revokes the grant."""
    parts = _split_refresh(form.get("refresh_token") or "")
    grant = db.get(OAuthGrant, parts[0]) if parts else None
    if parts is None or grant is None or grant.revoked_at is not None:
        raise OAuthError("invalid_grant", "unknown or revoked refresh token")
    presented = _sha256(parts[1])
    if not hmac.compare_digest(presented, grant.refresh_hash):
        if grant.previous_refresh_hash and hmac.compare_digest(presented, grant.previous_refresh_hash):
            grant.revoked_at = now()  # replay of a rotated token: someone else holds a copy
            db.commit()
        raise OAuthError("invalid_grant", "unknown or revoked refresh token")
    if form.get("client_id") != grant.client_id:
        raise OAuthError("invalid_grant", "refresh token was issued to another client")
    if form.get("resource") and canonical(form["resource"]) != canonical(grant.resource):
        raise OAuthError("invalid_target", "resource does not match the grant")
    if _aware(grant.expires_at) < now():
        raise OAuthError("invalid_grant", "refresh token expired; connect again")
    user = _active_user(db, grant.user_id)
    if user is None or int(user.session_epoch or 0) != grant.epoch:
        raise OAuthError("invalid_grant", "the user signed out or was disabled; connect again")
    grant.last_used_at = now()
    out = _token_response(grant, user)
    db.commit()
    return out, user.username


def revoke_token(token: str, db: Session) -> OAuthGrant | None:
    """RFC 7009: revoke the grant behind a refresh or access token. Unknown tokens are ignored."""
    grant: OAuthGrant | None = None
    if (parts := _split_refresh(token)) is not None:
        g = db.get(OAuthGrant, parts[0])
        if g is not None and hmac.compare_digest(_sha256(parts[1]), g.refresh_hash):
            grant = g
    else:
        claims = mcp_claims(token, None)
        if claims is not None:
            grant = db.get(OAuthGrant, str(claims.get("gid")))
    if grant is not None and grant.revoked_at is None:
        grant.revoked_at = now()
        db.commit()
    return grant


# --- Access-token validation ------------------------------------------------------------------------------------


def is_mcp_token(token: str) -> bool:
    """True for a JWT whose (unverified) type is ``mcp``; the caller still validates it."""
    try:
        return jwt.decode(token, options={"verify_signature": False}).get("typ") == TOKEN_TYPE
    except jwt.PyJWTError:
        return False


def mcp_claims(token: str, audience: str | None) -> dict[str, Any] | None:
    try:
        claims = jwt.decode(
            token,
            get_settings().jwt_secret.get_secret_value(),
            algorithms=["HS256"],
            issuer="openlakehouse",
            audience=audience,
            options={"verify_aud": audience is not None},
        )
    except jwt.PyJWTError:
        return None
    if claims.get("typ") != TOKEN_TYPE:
        return None
    if audience is not None and canonical(str(claims.get("aud"))) != canonical(audience):
        return None
    return claims


def principal_from_access_token(token: str, request: Request, db: Session) -> Principal | None:
    """Validate an MCP access token for this server: signature, expiry, audience, live grant, active user, epoch."""
    claims = mcp_claims(token, resource(request))
    if claims is None:
        return None
    grant = db.get(OAuthGrant, str(claims.get("gid")))
    if grant is None or grant.revoked_at is not None or grant.user_id != claims.get("sub"):
        return None
    user = _active_user(db, str(claims.get("sub")))
    if user is None or int(user.session_epoch or 0) != int(claims.get("sep") or 0):
        return None
    scopes = tuple(str(claims.get("scope") or "").split())
    if WRITE_SCOPE in scopes and not get_settings().mcp_write_tools:
        scopes = tuple(s for s in scopes if s != WRITE_SCOPE)
    return Principal(
        id=user.id,
        username=user.username,
        role=user.role,
        scope="mcp",
        epoch=int(user.session_epoch or 0),
        oauth_scopes=scopes,
        client=grant.client_name,
        grant_id=grant.id,
    )


def grants_of(user_id: str, db: Session) -> list[OAuthGrant]:
    at = now()
    rows = db.scalars(select(OAuthGrant).where(OAuthGrant.user_id == user_id, OAuthGrant.revoked_at.is_(None))).all()
    return sorted(
        (g for g in rows if _aware(g.expires_at) >= at),
        key=lambda g: _aware(g.last_used_at) or _aware(g.created_at) or at,
        reverse=True,
    )
