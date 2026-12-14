"""Single sign-on (ADR-0032): the OIDC flow against an in-process provider, its security checks, and accounts.

An optional test drives a real Keycloak when OLH_OIDC_TEST_KEYCLOAK points at one that imported
infra/compose/fixtures/keycloak-realm.json (e.g. http://127.0.0.1:18080).
"""

from __future__ import annotations

import html
import json
import os
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

CLIENT_ID, CLIENT_SECRET = "olh-test", "test-client-secret"  # pragma: allowlist secret
REDIRECT = "https://workspace.test/api/auth/oidc/callback"


class FakeIdP:
    """Minimal OIDC provider: discovery, JWKS, and a token endpoint that returns a token built by the test."""

    def __init__(self):
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.kid = "k1"
        self.codes: dict[str, dict] = {}  # code -> {"claims": ..., "verifier": ...}
        self.token_requests: list[dict] = []
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.issuer = self.url + "/realm"

    def jwk(self):
        pub = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(self.key.public_key()))
        return {**pub, "kid": self.kid, "use": "sig", "alg": "RS256"}

    def sign(self, claims, alg="RS256", key=None, kid=None):
        return jwt.encode(claims, key or self.key, algorithm=alg, headers={"kid": kid or self.kid})

    def claims(self, nonce, **over):
        now = int(time.time())
        base = {
            "iss": self.issuer,
            "aud": CLIENT_ID,
            "sub": "u-123",
            "iat": now,
            "exp": now + 300,
            "nonce": nonce,
            "preferred_username": "ada",
            "name": "Ada L",
            "groups": ["/olh-analysts"],
        }
        base.update(over)
        return base

    def _handler(self):
        idp = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _json(self, code, body):
                data = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):  # noqa: N802
                if self.path == "/realm/.well-known/openid-configuration":
                    return self._json(
                        200,
                        {
                            "issuer": idp.issuer,
                            "authorization_endpoint": idp.url + "/realm/auth",
                            "token_endpoint": idp.url + "/realm/token",
                            "jwks_uri": idp.url + "/realm/jwks",
                        },
                    )
                if self.path == "/realm/jwks":
                    return self._json(200, {"keys": [idp.jwk()]})
                return self._json(404, {})

            def do_POST(self):  # noqa: N802
                form = {
                    k: v[0] for k, v in parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode()).items()
                }
                idp.token_requests.append({"form": form, "auth": self.headers.get("Authorization")})
                entry = idp.codes.get(form.get("code", ""))
                if entry is None:
                    return self._json(400, {"error": "invalid_grant"})
                return self._json(200, {"id_token": entry["token"], "access_token": "x", "token_type": "Bearer"})

        return H


@pytest.fixture
def env(control_db, monkeypatch):
    from openlakehouse import oidc
    from openlakehouse.config import get_settings
    from openlakehouse.main import create_app

    idp = FakeIdP()
    monkeypatch.setenv("OLH_OIDC_ISSUER", idp.issuer)
    monkeypatch.setenv("OLH_OIDC_CLIENT_ID", CLIENT_ID)
    monkeypatch.setenv("OLH_OIDC_CLIENT_SECRET", CLIENT_SECRET)
    monkeypatch.setenv("OLH_OIDC_REDIRECT_URL", REDIRECT)
    get_settings.cache_clear()
    oidc.clear_cache()
    client = TestClient(create_app(run_startup=False), base_url="https://workspace.test", follow_redirects=False)
    yield {"client": client, "idp": idp}
    idp.server.shutdown()
    oidc.clear_cache()
    get_settings.cache_clear()


def start(env, next_path="/sql"):
    r = env["client"].get("/api/auth/oidc/login", params={"next": next_path})
    assert r.status_code == 303, r.text
    loc = urlsplit(r.headers["location"])
    q = {k: v[0] for k, v in parse_qs(loc.query).items()}
    cookie = r.cookies.get("olh_oidc")
    assert cookie and "HttpOnly" in r.headers["set-cookie"] and "Secure" in r.headers["set-cookie"]
    assert "Path=/api/auth/oidc" in r.headers["set-cookie"]
    return q, cookie, loc


def finish(env, q, cookie, token=None, code="c1", state=None, **claim_over):
    idp = env["idp"]
    idp.codes[code] = {"token": token or idp.sign(idp.claims(q["nonce"], **claim_over))}
    env["client"].cookies.clear()
    r = env["client"].get(
        "/api/auth/oidc/callback", params={"code": code, "state": state or q["state"]}, cookies={"olh_oidc": cookie}
    )
    assert r.status_code == 303, r.text
    frag = {k: unquote(v) for k, v in (x.split("=", 1) for x in urlsplit(r.headers["location"]).fragment.split("&"))}
    assert urlsplit(r.headers["location"]).path == "/login"
    return frag


def _audit(action):
    from openlakehouse.db import AuditEvent, session_scope

    with session_scope() as db:
        return [(e.username, e.outcome, e.detail) for e in db.query(AuditEvent).filter_by(action=action)]


def test_config_and_disabled(env, monkeypatch):
    from openlakehouse.config import get_settings

    assert env["client"].get("/api/auth/oidc/config").json() == {"enabled": True, "name": "single sign-on"}
    monkeypatch.delenv("OLH_OIDC_ISSUER")
    get_settings.cache_clear()
    assert env["client"].get("/api/auth/oidc/config").json() == {"enabled": False, "name": None}
    assert env["client"].get("/api/auth/oidc/login").status_code == 404
    assert env["client"].get("/api/auth/oidc/callback", params={"code": "x", "state": "y"}).status_code == 404


def test_full_flow_provisions_user_with_mapped_role(env):
    q, cookie, loc = start(env)
    assert f"{loc.scheme}://{loc.netloc}{loc.path}" == env["idp"].url + "/realm/auth"
    assert q["client_id"] == CLIENT_ID and q["redirect_uri"] == REDIRECT and q["response_type"] == "code"
    assert q["code_challenge_method"] == "S256" and len(q["code_challenge"]) == 43
    assert "openid" in q["scope"].split()
    frag = finish(env, q, cookie)
    assert frag["next"] == "/sql" and "sso_token" in frag
    # The code was exchanged with the client secret and the PKCE verifier.
    req = env["idp"].token_requests[-1]
    assert req["form"]["grant_type"] == "authorization_code" and req["form"]["redirect_uri"] == REDIRECT
    assert req["auth"].startswith("Basic ") and len(req["form"]["code_verifier"]) >= 43
    token = frag["sso_token"]
    me = env["client"].get("/api/auth/me", headers={"Authorization": f"Bearer {token}"}).json()
    assert me["username"] == "ada" and me["role"] == "analyst" and me["auth_source"] == "oidc"
    assert me["display_name"] == "Ada L"
    assert _audit("auth.sso.provision") == [("ada", "allowed", "role=analyst")]

    # Next login: the provider's groups changed; the role follows. Same subject, same account.
    q, cookie, _ = start(env)
    frag = finish(env, q, cookie, code="c2", groups=["olh-viewers", "olh-engineers"])
    me = env["client"].get("/api/auth/me", headers={"Authorization": f"Bearer {frag['sso_token']}"}).json()
    assert (
        me["role"] == "engineer"
        and me["id"] == env["client"].get("/api/auth/me", headers={"Authorization": f"Bearer {token}"}).json()["id"]
    )
    assert _audit("auth.sso.role")[0][2] == "analyst -> engineer (from provider)"


@pytest.mark.parametrize(
    ("case", "expect"),
    [
        ("wrong_aud", "not valid"),
        ("wrong_iss", "not valid"),
        ("expired", "not valid"),
        ("bad_nonce", "does not belong"),
        ("foreign_key", "not valid"),
        ("unknown_kid", "signing key"),
        ("hs256", "unsupported algorithm"),
        ("alg_none", "unsupported algorithm"),
        ("no_group", "not allowed"),
        ("bad_username", "no usable username"),
    ],
)
def test_id_token_checks(env, case, expect):
    idp = env["idp"]
    q, cookie, _ = start(env)
    c = idp.claims(q["nonce"])
    token = None
    if case == "wrong_aud":
        c["aud"] = "someone-else"
    elif case == "wrong_iss":
        c["iss"] = "https://evil.test/realm"
    elif case == "expired":
        c["exp"] = int(time.time()) - 3600
    elif case == "bad_nonce":
        c["nonce"] = "other"
    elif case == "foreign_key":
        token = idp.sign(c, key=rsa.generate_private_key(public_exponent=65537, key_size=2048))
    elif case == "unknown_kid":
        token = idp.sign(c, kid="nope")
    elif case == "hs256":
        token = jwt.encode(c, CLIENT_SECRET, algorithm="HS256", headers={"kid": idp.kid})
    elif case == "alg_none":
        token = jwt.encode(c, None, algorithm="none")
    elif case == "no_group":
        c["groups"] = ["staff"]
    elif case == "bad_username":
        c["preferred_username"] = "a b/../c"
    frag = finish(env, q, cookie, token=token or idp.sign(c))
    assert "sso_token" not in frag and expect in frag["sso_error"]
    assert _audit("auth.sso")[-1][1] == "denied"


def test_flow_binding_state_cookie_and_next(env, monkeypatch):
    q, cookie, _ = start(env, next_path="https://evil.test/")
    frag = finish(env, q, cookie, state="forged")
    assert "did not match" in frag["sso_error"]
    frag = finish(env, q, cookie="garbage")
    assert "expired" in frag["sso_error"]
    frag = finish(env, q, cookie)
    assert frag["next"] == "/"  # an off-site next is replaced by the workspace root
    from openlakehouse.oidc import safe_next

    for bad in ("//evil.test", "/\\evil", "/api/admin", "javascript:x", "/x\r\nSet-Cookie: a"):
        assert safe_next(bad) == "/"
    assert safe_next("/catalog?ns=gld_x") == "/catalog?ns=gld_x"
    # The provider reported an error instead of a code.
    env["client"].cookies.clear()
    r = env["client"].get("/api/auth/oidc/callback", params={"error": "access_denied"})
    assert "sso_error" in urlsplit(r.headers["location"]).fragment


def test_default_role_and_role_map(env, monkeypatch):
    from openlakehouse.config import get_settings

    monkeypatch.setenv("OLH_OIDC_DEFAULT_ROLE", "viewer")
    monkeypatch.setenv("OLH_OIDC_ROLE_MAP", "data-team=engineer, bogus=root, admins=admin")
    get_settings.cache_clear()
    from openlakehouse.oidc import map_role

    assert map_role({"groups": ["staff"]}) == "viewer"
    assert map_role({"groups": ["/data-team", "admins"]}) == "admin"
    assert map_role({"groups": "data-team"}) == "engineer"
    assert map_role({}) == "viewer"


def test_accounts_are_never_taken_over_and_sso_users_have_no_password(env):
    from openlakehouse.db import User, session_scope
    from openlakehouse.security import hash_password, issue_token

    with session_scope() as db:
        db.add(User(username="ada", display_name="local ada", role="admin", password_hash=hash_password("p" * 12)))
        admin = User(username="root", display_name="root", role="admin", password_hash=hash_password("r" * 12))
        db.add(admin)
        db.commit()
        admin_token = issue_token(admin)[0]
    q, cookie, _ = start(env)
    frag = finish(env, q, cookie)
    assert "already exists" in frag["sso_error"]
    assert _audit("auth.sso")[-1] == ("ada", "denied", "username belongs to another account")

    q, cookie, _ = start(env)
    frag = finish(env, q, cookie, code="c3", preferred_username="grace", sub="u-456")
    c = env["client"]
    assert c.post("/api/auth/login", json={"username": "grace", "password": "!sso"}).status_code == 401
    users = c.get("/api/users", headers={"Authorization": f"Bearer {admin_token}"}).json()
    grace = next(u for u in users if u["username"] == "grace")
    h = {"Authorization": f"Bearer {admin_token}"}
    assert c.patch(f"/api/users/{grace['id']}", json={"password": "x" * 12}, headers=h).status_code == 422
    assert c.patch(f"/api/users/{grace['id']}", json={"role": "admin"}, headers=h).status_code == 422
    assert c.patch(f"/api/users/{grace['id']}", json={"disabled": True}, headers=h).status_code == 200
    # A disabled SSO user cannot sign in, and their old token stops working.
    assert c.get("/api/auth/me", headers={"Authorization": f"Bearer {frag['sso_token']}"}).status_code == 401
    q, cookie, _ = start(env)
    frag = finish(env, q, cookie, code="c4", preferred_username="grace", sub="u-456")
    assert "disabled" in frag["sso_error"]


def test_provider_unreachable(env, monkeypatch):
    from openlakehouse import oidc
    from openlakehouse.config import get_settings

    monkeypatch.setenv("OLH_OIDC_ISSUER", "http://127.0.0.1:9/realm")
    get_settings.cache_clear()
    oidc.clear_cache()
    r = env["client"].get("/api/auth/oidc/login")
    assert r.status_code == 303 and "unreachable" in urlsplit(r.headers["location"]).fragment


# ---- a real Keycloak (optional) ---------------------------------------------------------------------------------

KEYCLOAK = os.environ.get("OLH_OIDC_TEST_KEYCLOAK")


def keycloak_login(authorize_url: str, username: str, password: str) -> str:
    """Drive Keycloak's login form like a browser; return the redirect back to the workspace."""
    with httpx.Client(follow_redirects=True, timeout=30) as b:
        page = b.get(authorize_url)
        assert page.status_code == 200, page.text[:500]
        form = re.search(r'<form[^>]*id="kc-form-login"[^>]*>', page.text, re.S)
        assert form, page.text[:2000]
        action = html.unescape(re.search(r'action="([^"]+)"', form.group(0)).group(1))
        # Keycloak marks its session cookies Secure; send them back over plain HTTP as a browser on localhost would.
        jar = "; ".join(f"{c.name}={c.value}" for c in b.cookies.jar)
        r = b.post(
            action,
            data={"username": username, "password": password, "credentialId": ""},
            headers={"Cookie": jar},
            follow_redirects=False,
        )
        assert r.status_code == 302, r.text[:1000]
        return r.headers["location"]


@pytest.mark.skipif(not KEYCLOAK, reason="set OLH_OIDC_TEST_KEYCLOAK to test against a real Keycloak")
def test_real_keycloak(control_db, monkeypatch):
    from openlakehouse import oidc
    from openlakehouse.config import get_settings
    from openlakehouse.main import create_app

    realm = json.loads(
        Path(__file__).resolve().parents[3].joinpath("infra/compose/fixtures/keycloak-realm.json").read_text()
    )
    client = realm["clients"][0]
    monkeypatch.setenv("OLH_OIDC_ISSUER", f"{KEYCLOAK}/realms/openlakehouse")
    monkeypatch.setenv("OLH_OIDC_CLIENT_ID", client["clientId"])
    monkeypatch.setenv("OLH_OIDC_CLIENT_SECRET", client["secret"])
    monkeypatch.setenv("OLH_OIDC_REDIRECT_URL", client["redirectUris"][0])
    get_settings.cache_clear()
    oidc.clear_cache()
    tc = TestClient(create_app(run_startup=False), base_url="https://web:8443", follow_redirects=False)
    roles = {}
    for user, pw in (
        ("sso-analyst", "sso-analyst-pw"),
        ("sso-engineer", "sso-engineer-pw"),
        ("sso-outsider", "sso-outsider-pw"),
    ):
        r = tc.get("/api/auth/oidc/login", params={"next": "/catalog"})
        back = urlsplit(keycloak_login(r.headers["location"], user, pw))
        assert f"{back.scheme}://{back.netloc}{back.path}" == client["redirectUris"][0]
        tc.cookies.clear()
        r = tc.get(f"/api/auth/oidc/callback?{back.query}", cookies={"olh_oidc": r.cookies["olh_oidc"]})
        frag = {
            k: unquote(v) for k, v in (x.split("=", 1) for x in urlsplit(r.headers["location"]).fragment.split("&"))
        }
        if "sso_token" in frag:
            roles[user] = tc.get("/api/auth/me", headers={"Authorization": f"Bearer {frag['sso_token']}"}).json()[
                "role"
            ]
        else:
            roles[user] = frag["sso_error"]
    assert roles["sso-analyst"] == "analyst" and roles["sso-engineer"] == "engineer"
    assert "not allowed" in roles["sso-outsider"]
    get_settings.cache_clear()
    oidc.clear_cache()


def test_realm_fixture_matches_the_defaults():
    from openlakehouse.config import Settings

    realm = json.loads(
        Path(__file__).resolve().parents[3].joinpath("infra/compose/fixtures/keycloak-realm.json").read_text()
    )
    defaults = Settings.model_fields["oidc_role_map"].default
    for group in realm["groups"]:
        assert f"{group['name']}=" in defaults
    mapper = realm["clients"][0]["protocolMappers"][0]
    assert mapper["config"]["claim.name"] == Settings.model_fields["oidc_role_claim"].default
    assert realm["clients"][0]["attributes"]["pkce.code.challenge.method"] == "S256"


# ---- single logout (ADR-0039) -------------------------------------------------------------------------------------


def _me(env, token):
    return env["client"].get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})


def test_sign_out_everywhere_ends_sessions_and_returns_end_session_url(env, monkeypatch):
    from openlakehouse import oidc
    from openlakehouse.db import User, session_scope
    from openlakehouse.security import hash_password, issue_token

    q, cookie, _ = start(env)
    t1 = finish(env, q, cookie)["sso_token"]
    q, cookie, _ = start(env)
    t2 = finish(env, q, cookie, code="c2")["sso_token"]
    assert _me(env, t1).status_code == 200 and _me(env, t2).status_code == 200
    # A notebook token minted from the session inherits its epoch.
    from openlakehouse.security import issue_notebook_token, principal_from_token

    with session_scope() as db:
        nb_token = issue_notebook_token(principal_from_token(t1, db), 600, "test")
    assert _me(env, nb_token).status_code == 200

    real = oidc.discovery

    def with_end_session(*a, **kw):
        return {**real(*a, **kw), "end_session_endpoint": env["idp"].url + "/realm/logout"}

    monkeypatch.setattr(oidc, "discovery", with_end_session)
    r = env["client"].post("/api/auth/logout", headers={"Authorization": f"Bearer {t1}"})
    assert r.status_code == 200, r.text
    url = urlsplit(r.json()["end_session_url"])
    assert f"{url.scheme}://{url.netloc}{url.path}" == env["idp"].url + "/realm/logout"
    qs = parse_qs(url.query)
    assert qs["client_id"] == [CLIENT_ID] and qs["post_logout_redirect_uri"] == ["https://workspace.test/login"]
    # Both sessions are gone, not only the one that signed out.
    for t in (t1, t2):
        r = _me(env, t)
        assert r.status_code == 401 and "Signed out" in r.json()["detail"]
    assert _me(env, nb_token).status_code == 401
    assert _audit("auth.logout")[0][:2] == ("ada", "allowed")
    # Signing in again works.
    q, cookie, _ = start(env)
    assert _me(env, finish(env, q, cookie, code="c3")["sso_token"]).status_code == 200

    # A local account: no end_session_url, sessions end too.
    with session_scope() as db:
        u = User(username="lin", display_name="lin", role="viewer", password_hash=hash_password("l" * 12))
        db.add(u)
        db.commit()
        tok = issue_token(u)[0]
    r = env["client"].post("/api/auth/logout", headers={"Authorization": f"Bearer {tok}"})
    assert r.json() == {"end_session_url": None} and _me(env, tok).status_code == 401


def test_admin_disable_and_password_reset_end_sessions(env):
    from openlakehouse.db import User, session_scope
    from openlakehouse.security import hash_password, issue_token

    with session_scope() as db:
        admin = User(username="root", display_name="root", role="admin", password_hash=hash_password("r" * 12))
        bob = User(username="bob", display_name="bob", role="viewer", password_hash=hash_password("b" * 12))
        db.add_all([admin, bob])
        db.commit()
        admin_token, bob_token, bob_id = issue_token(admin)[0], issue_token(bob)[0], bob.id
    h = {"Authorization": f"Bearer {admin_token}"}
    c = env["client"]
    assert c.patch(f"/api/users/{bob_id}", json={"password": "n" * 12}, headers=h).status_code == 200
    assert _me(env, bob_token).status_code == 401
    bob_token = c.post("/api/auth/login", json={"username": "bob", "password": "n" * 12}).json()["access_token"]
    assert _me(env, bob_token).status_code == 200
    assert c.patch(f"/api/users/{bob_id}", json={"disabled": True}, headers=h).status_code == 200
    assert c.patch(f"/api/users/{bob_id}", json={"disabled": False}, headers=h).status_code == 200
    assert _me(env, bob_token).status_code == 401  # re-enabling does not bring the old session back
    assert _me(env, admin_token).status_code == 200


def _logout_token(idp, **over):
    now = int(time.time())
    claims = {
        "iss": idp.issuer,
        "aud": CLIENT_ID,
        "iat": now,
        "jti": f"j-{time.monotonic_ns()}",
        "sub": "u-123",
        "events": {"http://schemas.openid.net/event/backchannel-logout": {}},
    }
    claims.update(over)
    return idp.sign({k: v for k, v in claims.items() if v is not None})


def test_backchannel_logout(env):
    from openlakehouse import oidc

    idp, c = env["idp"], env["client"]
    q, cookie, _ = start(env)
    token = finish(env, q, cookie)["sso_token"]
    url = "/api/auth/oidc/backchannel-logout"

    bad = {
        "no event": _logout_token(idp, events=None),
        "nonce": _logout_token(idp, nonce="n"),
        "other audience": _logout_token(idp, aud="someone-else"),
        "other issuer": _logout_token(idp, iss="https://evil.test"),
        "stale": _logout_token(idp, iat=int(time.time()) - 3600),
        "no sub": _logout_token(idp, sub=None, sid="s1"),
        "forged": idp.sign(
            jwt.decode(_logout_token(idp), options={"verify_signature": False}),
            key=rsa.generate_private_key(public_exponent=65537, key_size=2048),
        ),
    }
    for case, t in bad.items():
        r = c.post(url, data={"logout_token": t})
        assert r.status_code == 400, case
        assert r.json()["error"] == "invalid_request" and r.headers["cache-control"] == "no-store", case
    assert c.post(url, data={}).status_code == 400
    assert _me(env, token).status_code == 200  # nothing above signed the user out

    good = _logout_token(idp)
    r = c.post(url, data={"logout_token": good})
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    assert _me(env, token).status_code == 401
    assert _audit("auth.sso.logout")[-1][:2] == ("ada", "allowed")
    # Replay of the same token is refused; an unknown subject is accepted and changes nothing.
    assert c.post(url, data={"logout_token": good}).status_code == 400
    assert c.post(url, data={"logout_token": _logout_token(idp, sub="nobody")}).status_code == 200
    oidc.clear_cache()


def test_scim_provisioned_account_is_bound_on_first_sign_in(env):
    from openlakehouse.db import User, session_scope

    sso_only = {"password_hash": "!sso", "auth_source": "oidc"}  # SCIM-provisioned: no password
    with session_scope() as db:
        u = User(username="ada", display_name="Ada", role="analyst", scim_active=True, disabled=False, **sso_only)
        off = User(username="grace", display_name="Grace", role="viewer", scim_active=False, disabled=True, **sso_only)
        db.add_all([u, off])
        db.commit()
        uid = u.id
    q, cookie, _ = start(env)
    token = finish(env, q, cookie)["sso_token"]
    me = _me(env, token).json()
    assert me["id"] == uid and me["role"] == "analyst"
    assert _audit("auth.sso.bind")[0][:2] == ("ada", "allowed") and _audit("auth.sso.provision") == []
    with session_scope() as db:
        assert db.get(User, uid).external_id == f"{env['idp'].issuer}|u-123"
    # Next sign-in finds it by subject.
    q, cookie, _ = start(env)
    assert _me(env, finish(env, q, cookie, code="c2")["sso_token"]).json()["id"] == uid
    # A deactivated SCIM account is bound but refused.
    q, cookie, _ = start(env)
    frag = finish(env, q, cookie, code="c3", preferred_username="grace", sub="u-9")
    assert "disabled" in frag["sso_error"]
