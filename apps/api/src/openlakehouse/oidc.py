"""Single sign-on with OpenID Connect (ADR-0032).

Authorization-code flow with PKCE (S256), ``state`` and ``nonce``, for a confidential client. The browser only ever
sees the provider's login page and, at the end, a platform session token in a URL fragment; the authorization code
is exchanged and the ID token validated by the API:

* signature against the provider's JWKS (RS/ES/PS algorithms only, never ``none`` or HMAC),
* ``iss`` equal to the configured issuer, ``aud`` containing the client id, ``exp``/``iat``, and the ``nonce``
  bound to the browser's signed, short-lived, HttpOnly flow cookie.

The platform role comes from a claim (``groups`` by default) through an explicit mapping, re-evaluated at every
login, so the identity provider stays the source of truth. A local password account is never taken over by an
SSO login with the same username.
"""

from __future__ import annotations

import base64
import hashlib
import secrets
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlencode

import httpx
import jwt

from .config import get_settings

FLOW_COOKIE = "olh_oidc"
FLOW_TTL_S = 600
ALLOWED_ALGS = ["RS256", "RS384", "RS512", "PS256", "PS384", "PS512", "ES256", "ES384", "ES512"]
_DISCOVERY_TTL_S = 300
_cache: dict[str, tuple[float, Any]] = {}


class OidcError(Exception):
    """The flow failed; ``public`` is safe to show the user, the detail goes to the audit log."""

    def __init__(self, public: str, detail: str = "") -> None:
        super().__init__(public)
        self.public = public
        self.detail = detail or public


@dataclass(frozen=True)
class Identity:
    subject: str  # "<issuer>|<sub>", stable and unique per provider
    username: str
    display_name: str
    role: str


def enabled() -> bool:
    s = get_settings()
    return bool(s.oidc_issuer and s.oidc_client_id and s.oidc_client_secret and s.oidc_redirect_url)


def _http() -> httpx.Client:
    return httpx.Client(timeout=15, follow_redirects=False)


def discovery() -> dict[str, Any]:
    s = get_settings()
    base = (s.oidc_discovery_url or s.oidc_issuer or "").rstrip("/")
    url = f"{base}/.well-known/openid-configuration"
    hit = _cache.get(url)
    if hit and hit[0] > time.monotonic():
        return hit[1]
    try:
        with _http() as c:
            r = c.get(url)
        r.raise_for_status()
        doc = r.json()
    except (httpx.HTTPError, ValueError) as e:
        raise OidcError("The identity provider is unreachable", f"discovery {url}: {type(e).__name__}") from None
    for key in ("authorization_endpoint", "token_endpoint", "jwks_uri"):
        if not isinstance(doc.get(key), str):
            raise OidcError("The identity provider's configuration is incomplete", f"discovery lacks {key}")
    _cache[url] = (time.monotonic() + _DISCOVERY_TTL_S, doc)
    return doc


def _jwks(uri: str, refresh: bool = False) -> dict[str, Any]:
    hit = _cache.get(uri)
    if hit and hit[0] > time.monotonic() and not refresh:
        return hit[1]
    try:
        with _http() as c:
            r = c.get(uri)
        r.raise_for_status()
        keys = r.json()
    except (httpx.HTTPError, ValueError) as e:
        raise OidcError("The identity provider is unreachable", f"jwks: {type(e).__name__}") from None
    _cache[uri] = (time.monotonic() + _DISCOVERY_TTL_S, keys)
    return keys


def clear_cache() -> None:
    _cache.clear()


# ---- the flow ---------------------------------------------------------------------------------------------------


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def start(next_path: str) -> tuple[str, str]:
    """(authorization URL to redirect the browser to, signed flow cookie value)."""
    s = get_settings()
    doc = discovery()
    state, nonce, verifier = secrets.token_urlsafe(24), secrets.token_urlsafe(24), secrets.token_urlsafe(48)
    challenge = _b64(hashlib.sha256(verifier.encode()).digest())
    query = {
        "response_type": "code",
        "client_id": s.oidc_client_id,
        "redirect_uri": s.oidc_redirect_url,
        "scope": s.oidc_scopes,
        "state": state,
        "nonce": nonce,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    now = datetime.now(UTC)
    cookie = jwt.encode(
        {
            "st": state,
            "nn": nonce,
            "cv": verifier,
            "nx": safe_next(next_path),
            "typ": "oidc-flow",
            "iat": now,
            "exp": now + timedelta(seconds=FLOW_TTL_S),
            "iss": "openlakehouse",
        },
        s.jwt_secret.get_secret_value(),
        algorithm="HS256",
    )
    sep = "&" if "?" in doc["authorization_endpoint"] else "?"
    return f"{doc['authorization_endpoint']}{sep}{urlencode(query)}", cookie


def safe_next(path: str | None) -> str:
    """Only same-origin workspace paths; anything else becomes ``/``."""
    p = (path or "/").strip()
    if not p.startswith("/") or p.startswith("//") or "\\" in p or "\n" in p or "\r" in p or p.startswith("/api/"):
        return "/"
    return p[:2048]  # long enough for an OAuth consent URL (ADR-0051)


def _flow(cookie: str | None) -> dict[str, Any]:
    if not cookie:
        raise OidcError("The sign-in session expired; start again", "missing flow cookie")
    try:
        claims = jwt.decode(
            cookie, get_settings().jwt_secret.get_secret_value(), algorithms=["HS256"], issuer="openlakehouse"
        )
    except jwt.PyJWTError as e:
        raise OidcError("The sign-in session expired; start again", f"flow cookie: {type(e).__name__}") from None
    if claims.get("typ") != "oidc-flow":
        raise OidcError("The sign-in session expired; start again", "wrong cookie type")
    return claims


def finish(code: str, state: str, cookie: str | None) -> tuple[Identity, str]:
    """Exchange the code, validate the ID token, map the role. Returns (identity, next path)."""
    s = get_settings()
    flow = _flow(cookie)
    if not secrets.compare_digest(str(flow.get("st", "")), state or ""):
        raise OidcError("The sign-in response did not match this browser; start again", "state mismatch")
    doc = discovery()
    try:
        with _http() as c:
            r = c.post(
                doc["token_endpoint"],
                data={
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": s.oidc_redirect_url,
                    "code_verifier": flow["cv"],
                },
                auth=(s.oidc_client_id or "", s.oidc_client_secret.get_secret_value() if s.oidc_client_secret else ""),
                headers={"Accept": "application/json"},
            )
    except httpx.HTTPError as e:
        raise OidcError("The identity provider is unreachable", f"token endpoint: {type(e).__name__}") from None
    if r.status_code != 200:
        raise OidcError("The identity provider refused the sign-in", f"token endpoint HTTP {r.status_code}")
    try:
        id_token = r.json()["id_token"]
    except (ValueError, KeyError, TypeError):
        raise OidcError("The identity provider returned no ID token", "token response without id_token") from None
    claims = validate_id_token(id_token, flow["nn"], doc["jwks_uri"])
    return identity_from_claims(claims), flow.get("nx") or "/"


def validate_id_token(token: str, nonce: str, jwks_uri: str) -> dict[str, Any]:
    s = get_settings()
    try:
        header = jwt.get_unverified_header(token)
    except jwt.PyJWTError:
        raise OidcError("The ID token is malformed", "unparseable header") from None
    alg = header.get("alg")
    if alg not in ALLOWED_ALGS:
        raise OidcError("The ID token is signed with an unsupported algorithm", f"alg={alg}")
    key = _signing_key(jwks_uri, header.get("kid"), alg)
    try:
        claims = jwt.decode(
            token,
            key=key,
            algorithms=[alg],
            audience=s.oidc_client_id,
            issuer=s.oidc_issuer,
            options={"require": ["exp", "iat", "iss", "aud", "sub"]},
            leeway=60,
        )
    except jwt.PyJWTError as e:
        raise OidcError("The ID token is not valid for this workspace", f"id_token: {type(e).__name__}: {e}") from None
    if not secrets.compare_digest(str(claims.get("nonce", "")), nonce):
        raise OidcError("The ID token does not belong to this sign-in", "nonce mismatch")
    aud = claims.get("aud")
    if isinstance(aud, list) and len(aud) > 1 and claims.get("azp") != s.oidc_client_id:
        raise OidcError("The ID token was issued to another client", "azp mismatch")
    return claims


BACKCHANNEL_EVENT = "http://schemas.openid.net/event/backchannel-logout"
_seen_logout_jtis: dict[str, float] = {}


def validate_logout_token(token: str) -> str:
    """Validate an OpenID Connect back-channel logout token (ADR-0039) and return the user's external id
    ("<issuer>|<sub>"). Signed by the provider's JWKS, issued to this client, recent, carrying the logout event and
    a ``sub``, never a ``nonce``; each ``jti`` is accepted once."""
    s = get_settings()
    try:
        header = jwt.get_unverified_header(token)
    except jwt.PyJWTError:
        raise OidcError("malformed logout token", "unparseable header") from None
    alg = header.get("alg")
    if alg not in ALLOWED_ALGS:
        raise OidcError("unsupported logout token algorithm", f"alg={alg}")
    key = _signing_key(discovery()["jwks_uri"], header.get("kid"), alg)
    try:
        claims = jwt.decode(
            token,
            key=key,
            algorithms=[alg],
            audience=s.oidc_client_id,
            issuer=s.oidc_issuer,
            options={"require": ["iat", "iss", "aud", "jti"]},
            leeway=60,
        )
    except jwt.PyJWTError as e:
        raise OidcError("invalid logout token", f"logout_token: {type(e).__name__}: {e}") from None
    events = claims.get("events")
    if not isinstance(events, dict) or BACKCHANNEL_EVENT not in events:
        raise OidcError("invalid logout token", "no back-channel logout event")
    if "nonce" in claims:
        raise OidcError("invalid logout token", "nonce present")
    if not claims.get("sub"):
        raise OidcError("logout tokens without sub are not supported", "sid-only logout token")
    if time.time() - float(claims["iat"]) > 300:
        raise OidcError("stale logout token", "iat older than 5 minutes")
    now = time.monotonic()
    for jti, until in list(_seen_logout_jtis.items()):
        if until < now:
            del _seen_logout_jtis[jti]
    if claims["jti"] in _seen_logout_jtis:
        raise OidcError("replayed logout token", "jti seen before")
    _seen_logout_jtis[claims["jti"]] = now + 600
    return f"{s.oidc_issuer}|{claims['sub']}"[:256]


def end_session_url() -> str | None:
    """The provider's RP-initiated logout URL that returns the browser to the login page, if it offers one."""
    s = get_settings()
    try:
        end = discovery().get("end_session_endpoint")
    except OidcError:
        return None
    if not isinstance(end, str) or not end:
        return None
    from urllib.parse import urlencode, urlsplit

    parts = urlsplit(s.oidc_redirect_url or "")
    back = f"{parts.scheme}://{parts.netloc}/login" if parts.scheme and parts.netloc else None
    query = {"client_id": s.oidc_client_id or ""}
    if back:
        query["post_logout_redirect_uri"] = back
    return f"{end}{'&' if '?' in end else '?'}{urlencode(query)}"


def _signing_key(jwks_uri: str, kid: str | None, alg: str):
    for refresh in (False, True):  # a new key after rotation: fetch the set once more
        for k in _jwks(jwks_uri, refresh=refresh).get("keys", []):
            if kid and k.get("kid") != kid:
                continue
            if k.get("use", "sig") != "sig":
                continue
            try:
                return jwt.PyJWK(k, algorithm=alg).key
            except jwt.PyJWTError:
                continue
    raise OidcError("The ID token's signing key is unknown", f"no JWKS key for kid={kid}")


# ---- identity and roles -----------------------------------------------------------------------------------------


def role_map() -> list[tuple[str, str]]:
    from .security import ROLES

    out = []
    for pair in get_settings().oidc_role_map.split(","):
        if "=" not in pair:
            continue
        value, role = (x.strip() for x in pair.rsplit("=", 1))
        if value and role in ROLES:
            out.append((value, role))
    return out


def map_role(claims: dict[str, Any]) -> str | None:
    from .security import ROLE_RANK, ROLES

    raw = claims.get(get_settings().oidc_role_claim)
    values = {raw} if isinstance(raw, str) else set(raw) if isinstance(raw, list) else set()
    # Keycloak reports groups as paths ("/olh-admins") unless "full group path" is off; accept both.
    values |= {v.lstrip("/") for v in values if isinstance(v, str)}
    granted = [role for value, role in role_map() if value in values]
    if granted:
        return max(granted, key=ROLE_RANK.__getitem__)
    default = get_settings().oidc_default_role.strip()
    return default if default in ROLES else None


_USERNAME_OK = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-@")


def identity_from_claims(claims: dict[str, Any]) -> Identity:
    s = get_settings()
    username = str(claims.get(s.oidc_username_claim) or claims.get("email") or "").strip()
    if not username or len(username) > 64 or not set(username) <= _USERNAME_OK:
        raise OidcError("Your account has no usable username for this workspace", f"username claim {username!r}")
    role = map_role(claims)
    if role is None:
        raise OidcError(
            "Your account is not allowed to use this workspace; ask an administrator for access",
            f"no role for {username} from claim {s.oidc_role_claim}",
        )
    display = str(claims.get("name") or username)[:128]
    return Identity(
        subject=f"{s.oidc_issuer}|{claims['sub']}"[:256], username=username, display_name=display, role=role
    )
