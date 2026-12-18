"""OAuth 2.1 for MCP clients (ADR-0051): discovery, client metadata documents and registration, consent, PKCE,
audience binding, refresh rotation and reuse detection, revocation, and that MCP tokens work nowhere else."""

from __future__ import annotations

import base64
import hashlib
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

CLIENT_ID = "https://agent.example.com/oauth/client.json"
REDIRECT = "http://127.0.0.1:33418/callback"
RESOURCE = "http://testserver/api/mcp"
VERIFIER = "v" * 20 + "-._~" + "x" * 30


def challenge(verifier: str = VERIFIER) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()


@pytest.fixture
def env(control_db, monkeypatch):
    from openlakehouse import oauth
    from openlakehouse.config import get_settings
    from openlakehouse.db import User, session_scope
    from openlakehouse.main import create_app
    from openlakehouse.security import hash_password, issue_token

    get_settings.cache_clear()
    oauth.clear_cache()
    fetched: list[str] = []
    docs = {
        CLIENT_ID: {
            "client_id": CLIENT_ID,
            "client_name": "Example Agent",
            "redirect_uris": ["http://127.0.0.1/callback"],
            "token_endpoint_auth_method": "none",
        }
    }

    def fake_fetch(url):
        fetched.append(url)
        if url not in docs:
            raise oauth.OAuthError("invalid_client", "client metadata returned HTTP 404", redirectable=False)
        return docs[url], 300.0

    monkeypatch.setattr(oauth, "fetch_metadata_document", fake_fetch)
    sessions = {}
    with session_scope() as db:
        for name, role in (("ana", "analyst"), ("vic", "viewer")):
            u = User(username=name, display_name=name, role=role, password_hash=hash_password("x" * 12))
            db.add(u)
            db.flush()
            sessions[name] = issue_token(u)[0]
        db.commit()
    client = TestClient(create_app(run_startup=False))
    yield {"client": client, "sessions": sessions, "fetched": fetched, "docs": docs}
    oauth.clear_cache()
    get_settings.cache_clear()


def auth(env, user="ana"):
    return {"Authorization": f"Bearer {env['sessions'][user]}"}


def params(**over):
    p = {
        "response_type": "code",
        "client_id": CLIENT_ID,
        "redirect_uri": REDIRECT,
        "code_challenge": challenge(),
        "code_challenge_method": "S256",
        "state": "st-1",
        "scope": "mcp",
        "resource": RESOURCE,
    }
    p.update(over)
    return {k: v for k, v in p.items() if v is not None}


def approve(env, user="ana", **over):
    r = env["client"].post(
        "/api/oauth/authorize", json={"params": params(**over), "approve": True}, headers=auth(env, user)
    )
    assert r.status_code == 200, r.text
    return r.json()["redirect"]


def code_of(redirect: str) -> str:
    q = parse_qs(urlsplit(redirect).query)
    assert q["state"] == ["st-1"] and q["iss"] == ["http://testserver"]
    return q["code"][0]


def token(env, **form):
    return env["client"].post("/api/oauth/token", data=form)


def exchange(env, code, **over):
    form = {
        "grant_type": "authorization_code",
        "code": code,
        "client_id": CLIENT_ID,
        "redirect_uri": REDIRECT,
        "code_verifier": VERIFIER,
        "resource": RESOURCE,
    }
    form.update(over)
    return token(env, **{k: v for k, v in form.items() if v is not None})


def connect(env, user="ana"):
    r = exchange(env, code_of(approve(env, user)))
    assert r.status_code == 200, r.text
    assert r.headers["cache-control"] == "no-store"
    return r.json()


def mcp(env, access, method="tools/list"):
    return env["client"].post(
        "/api/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": method},
        headers={"Authorization": f"Bearer {access}", "Accept": "application/json, text/event-stream"},
    )


def _audit(action):
    from openlakehouse.db import AuditEvent, session_scope

    with session_scope() as db:
        return [(a.username, a.outcome) for a in db.query(AuditEvent).filter_by(action=action).all()]


def test_discovery_from_the_401_challenge(env):
    c = env["client"]
    r = c.post("/api/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert r.status_code == 401
    www = r.headers["www-authenticate"]
    assert 'resource_metadata="http://testserver/.well-known/oauth-protected-resource/api/mcp"' in www
    assert 'scope="mcp"' in www
    prm = c.get("/.well-known/oauth-protected-resource/api/mcp").json()
    assert prm["resource"] == RESOURCE and prm["authorization_servers"] == ["http://testserver"]
    assert c.get("/.well-known/oauth-protected-resource").json() == prm
    asm = c.get("/.well-known/oauth-authorization-server").json()
    assert asm["issuer"] == "http://testserver"
    assert asm["code_challenge_methods_supported"] == ["S256"]
    assert asm["client_id_metadata_document_supported"] is True
    assert asm["authorization_response_iss_parameter_supported"] is True
    assert asm["authorization_endpoint"] == "http://testserver/oauth/authorize"
    assert asm["token_endpoint"] == "http://testserver/api/oauth/token"  # noqa: S105 — a URL
    assert asm["registration_endpoint"] == "http://testserver/api/oauth/register"


def test_public_url_and_forwarded_host_set_the_issuer(env, monkeypatch):
    c = env["client"]
    prm = c.get("/.well-known/oauth-protected-resource", headers={"X-Forwarded-Host": "lake.local:8444"}).json()
    assert prm["resource"] == "http://lake.local:8444/api/mcp"
    monkeypatch.setenv("OLH_PUBLIC_URL", "https://lake.example.com/")
    from openlakehouse.config import get_settings

    get_settings.cache_clear()
    asm = c.get("/.well-known/oauth-authorization-server").json()
    assert asm["issuer"] == "https://lake.example.com"
    assert asm["token_endpoint"] == "https://lake.example.com/api/oauth/token"  # noqa: S105 — a URL


def test_metadata_document_client_full_flow_reads_tools_as_the_user(env):
    c = env["client"]
    check = c.get("/api/oauth/authorize", params=params(), headers=auth(env)).json()["request"]
    assert check["client_name"] == "Example Agent" and check["kind"] == "metadata"
    assert check["client_host"] == "agent.example.com" and check["redirect_host"] == "127.0.0.1"
    tok = connect(env)
    assert tok["token_type"] == "Bearer" and tok["scope"] == "mcp"  # noqa: S105
    assert tok["refresh_token"].startswith("olhr_")
    r = mcp(env, tok["access_token"])
    assert r.status_code == 200
    names = {t["name"] for t in r.json()["result"]["tools"]}
    assert "run_sql" in names  # analyst tools: the token acts with the user's role
    assert ("ana", "allowed") in _audit("oauth.authorize")
    assert ("ana", "issued") in _audit("oauth.token")
    assert env["fetched"] == [CLIENT_ID]  # cached for the second validation (POST)


def test_consent_needs_a_signed_in_person(env):
    c = env["client"]
    assert c.get("/api/oauth/authorize", params=params()).status_code == 401
    r = c.post("/api/oauth/authorize", json={"params": params(), "approve": True})
    assert r.status_code == 401


def test_mcp_token_is_refused_by_the_rest_of_the_api(env):
    tok = connect(env)
    r = env["client"].get("/api/auth/me", headers={"Authorization": f"Bearer {tok['access_token']}"})
    assert r.status_code == 401
    r = env["client"].get("/api/catalog/namespaces", headers={"Authorization": f"Bearer {tok['access_token']}"})
    assert r.status_code == 401


def test_audience_is_checked(env):
    tok = connect(env)
    # The same token presented to "another" MCP server (a different host) is refused.
    r = env["client"].post(
        "/api/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        headers={"Authorization": f"Bearer {tok['access_token']}", "X-Forwarded-Host": "other.example"},
    )
    assert r.status_code == 401 and 'error="invalid_token"' in r.headers["www-authenticate"]
    # And a client cannot ask for a token for another resource.
    redirect = approve(env, resource="https://elsewhere.example/api/mcp")
    assert parse_qs(urlsplit(redirect).query)["error"] == ["invalid_target"]


@pytest.mark.parametrize(
    ("over", "error"),
    [
        ({"code_challenge_method": "plain"}, "invalid_request"),
        ({"code_challenge": None}, "invalid_request"),
        ({"response_type": "token"}, "unsupported_response_type"),
        ({"scope": "mcp admin"}, "invalid_scope"),
    ],
)
def test_bad_requests_go_back_to_the_verified_redirect(env, over, error):
    r = env["client"].get("/api/oauth/authorize", params=params(**over), headers=auth(env)).json()
    q = parse_qs(urlsplit(r["error_redirect"]).query)
    assert r["error_redirect"].startswith(REDIRECT) and q["error"] == [error] and q["state"] == ["st-1"]


def test_offline_access_is_accepted(env):
    r = env["client"].get("/api/oauth/authorize", params=params(scope="mcp offline_access"), headers=auth(env))
    assert r.json()["request"]["scope"] == "mcp"


@pytest.mark.parametrize(
    "over",
    [
        {"redirect_uri": "https://attacker.example/cb"},
        {"redirect_uri": "http://127.0.0.1:5000/other"},
        {"client_id": "https://agent.example.com/missing.json"},
        {"client_id": "http://agent.example.com/oauth/client.json"},
        {"client_id": "https://agent.example.com/"},
        {"client_id": "olhc_unknown"},
    ],
)
def test_unverified_client_or_redirect_is_never_redirected_to(env, over):
    r = env["client"].get("/api/oauth/authorize", params=params(**over), headers=auth(env))
    assert r.status_code == 400
    r = env["client"].post("/api/oauth/authorize", json={"params": params(**over), "approve": True}, headers=auth(env))
    assert r.status_code == 400


def test_metadata_document_must_match_its_url_and_be_safe(env):
    from openlakehouse import oauth

    bad = "https://agent.example.com/bad.json"
    env["docs"][bad] = {"client_id": CLIENT_ID, "client_name": "x", "redirect_uris": [REDIRECT]}
    assert env["client"].get("/api/oauth/authorize", params=params(client_id=bad), headers=auth(env)).status_code == 400
    oauth.clear_cache()
    env["docs"][bad] = {"client_id": bad, "client_name": "x", "redirect_uris": ["javascript:alert(1)"]}
    assert env["client"].get("/api/oauth/authorize", params=params(client_id=bad), headers=auth(env)).status_code == 400
    oauth.clear_cache()
    env["docs"][bad] = {"client_id": bad, "client_name": "x", "redirect_uris": ["http://evil.example/cb"]}
    assert env["client"].get("/api/oauth/authorize", params=params(client_id=bad), headers=auth(env)).status_code == 400


def test_client_host_allow_list(env, monkeypatch):
    from openlakehouse.config import get_settings

    monkeypatch.setenv("OLH_MCP_OAUTH_CLIENT_HOSTS", "trusted.example")
    get_settings.cache_clear()
    r = env["client"].get("/api/oauth/authorize", params=params(), headers=auth(env))
    assert r.status_code == 400 and "not allowed" in r.json()["detail"]


def test_metadata_fetch_refuses_private_addresses(env, monkeypatch):
    from openlakehouse import oauth

    monkeypatch.setattr(oauth.socket, "getaddrinfo", lambda *a, **k: [(2, 1, 6, "", ("10.0.0.5", 443))])
    with pytest.raises(oauth.OAuthError, match="not a public address"):
        oauth._check_public_address("internal.example", 443)
    monkeypatch.setattr(oauth.socket, "getaddrinfo", lambda *a, **k: [(2, 1, 6, "", ("169.254.169.254", 443))])
    with pytest.raises(oauth.OAuthError):
        oauth._check_public_address("metadata.example", 443)
    monkeypatch.setattr(oauth.socket, "getaddrinfo", lambda *a, **k: [(2, 1, 6, "", ("93.184.215.14", 443))])
    oauth._check_public_address("public.example", 443)


def test_code_is_single_use_and_bound_to_verifier_client_and_redirect(env):
    code = code_of(approve(env))
    assert exchange(env, code, code_verifier="w" * 50).json()["error"] == "invalid_grant"
    # A failed attempt still burns the code.
    assert exchange(env, code).json()["error"] == "invalid_grant"
    code = code_of(approve(env))
    assert exchange(env, code, redirect_uri="http://127.0.0.1:1/callback").json()["error"] == "invalid_grant"
    code = code_of(approve(env))
    assert exchange(env, code, client_id="https://agent.example.com/other.json").json()["error"] == "invalid_grant"
    # Reusing a redeemed code revokes the grant it produced.
    code = code_of(approve(env))
    first = exchange(env, code).json()
    assert mcp(env, first["access_token"]).status_code == 200
    assert exchange(env, code).json()["error"] == "invalid_grant"
    assert mcp(env, first["access_token"]).status_code == 401


def test_token_endpoint_wants_a_form(env):
    r = env["client"].post("/api/oauth/token", json={"grant_type": "authorization_code"})
    assert r.status_code == 400 and r.json()["error"] == "invalid_request"
    assert token(env, grant_type="password").json()["error"] == "unsupported_grant_type"


def test_refresh_rotates_and_reuse_revokes(env):
    tok = connect(env)
    r = token(env, grant_type="refresh_token", refresh_token=tok["refresh_token"], client_id=CLIENT_ID)
    assert r.status_code == 200, r.text
    new = r.json()
    assert new["refresh_token"] != tok["refresh_token"]
    assert mcp(env, new["access_token"]).status_code == 200
    # The old refresh token is replayed: the grant is revoked and its access tokens stop working.
    r = token(env, grant_type="refresh_token", refresh_token=tok["refresh_token"], client_id=CLIENT_ID)
    assert r.json()["error"] == "invalid_grant"
    assert mcp(env, new["access_token"]).status_code == 401
    r = token(env, grant_type="refresh_token", refresh_token=new["refresh_token"], client_id=CLIENT_ID)
    assert r.json()["error"] == "invalid_grant"


def test_refresh_needs_the_same_client(env):
    tok = connect(env)
    r = token(env, grant_type="refresh_token", refresh_token=tok["refresh_token"], client_id="olhc_x")
    assert r.json()["error"] == "invalid_grant"


def test_user_lists_and_revokes_connected_apps(env):
    tok = connect(env)
    c = env["client"]
    grants = c.get("/api/oauth/grants", headers=auth(env)).json()
    assert [g["client_name"] for g in grants] == ["Example Agent"]
    assert c.get("/api/oauth/grants", headers=auth(env, "vic")).json() == []
    assert c.delete(f"/api/oauth/grants/{grants[0]['id']}", headers=auth(env, "vic")).status_code == 404
    assert c.delete(f"/api/oauth/grants/{grants[0]['id']}", headers=auth(env)).status_code == 204
    assert mcp(env, tok["access_token"]).status_code == 401
    r = token(env, grant_type="refresh_token", refresh_token=tok["refresh_token"], client_id=CLIENT_ID)
    assert r.json()["error"] == "invalid_grant"
    assert c.get("/api/oauth/grants", headers=auth(env)).json() == []


def test_client_revocation_endpoint(env):
    tok = connect(env)
    r = env["client"].post("/api/oauth/revoke", data={"token": tok["refresh_token"]})
    assert r.status_code == 200
    assert mcp(env, tok["access_token"]).status_code == 401
    assert env["client"].post("/api/oauth/revoke", data={"token": "nonsense"}).status_code == 200


def test_sign_out_everywhere_and_role_changes_apply_at_once(env):
    from openlakehouse.db import User, session_scope
    from openlakehouse.security import revoke_sessions

    tok = connect(env)
    with session_scope() as db:
        u = db.query(User).filter_by(username="ana").one()
        u.role = "viewer"
        db.commit()
    names = {t["name"] for t in mcp(env, tok["access_token"]).json()["result"]["tools"]}
    assert "run_sql" not in names
    with session_scope() as db:
        revoke_sessions(db.query(User).filter_by(username="ana").one())
        db.commit()
    assert mcp(env, tok["access_token"]).status_code == 401
    r = token(env, grant_type="refresh_token", refresh_token=tok["refresh_token"], client_id=CLIENT_ID)
    assert r.json()["error"] == "invalid_grant"


def test_denying_sends_access_denied(env):
    r = env["client"].post("/api/oauth/authorize", json={"params": params(), "approve": False}, headers=auth(env))
    q = parse_qs(urlsplit(r.json()["redirect"]).query)
    assert q["error"] == ["access_denied"] and q["state"] == ["st-1"] and q["iss"] == ["http://testserver"]
    assert ("ana", "denied") in _audit("oauth.authorize")


def test_dynamic_client_registration(env):
    c = env["client"]
    r = c.post("/api/oauth/register", json={"client_name": "Old Client", "redirect_uris": ["http://localhost/cb"]})
    assert r.status_code == 201, r.text
    reg = r.json()
    assert reg["client_id"].startswith("olhc_")
    assert reg["token_endpoint_auth_method"] == "none"  # noqa: S105
    p = params(client_id=reg["client_id"], redirect_uri="http://localhost:9999/cb")
    check = c.get("/api/oauth/authorize", params=p, headers=auth(env)).json()["request"]
    assert check["kind"] == "registered" and check["client_name"] == "Old Client"
    redirect = c.post("/api/oauth/authorize", json={"params": p, "approve": True}, headers=auth(env)).json()["redirect"]
    r = exchange(env, code_of(redirect), client_id=reg["client_id"], redirect_uri="http://localhost:9999/cb")
    assert r.status_code == 200 and mcp(env, r.json()["access_token"]).status_code == 200
    assert c.post("/api/oauth/register", json={"redirect_uris": ["http://evil.example/cb"]}).status_code == 400
    bad = {"redirect_uris": ["http://localhost/cb"], "token_endpoint_auth_method": "client_secret_basic"}
    assert c.post("/api/oauth/register", json=bad).status_code == 400


def test_registration_can_be_switched_off(env, monkeypatch):
    from openlakehouse.config import get_settings

    monkeypatch.setenv("OLH_MCP_OAUTH_REGISTRATION_ENABLED", "false")
    get_settings.cache_clear()
    c = env["client"]
    assert "registration_endpoint" not in c.get("/.well-known/oauth-authorization-server").json()
    assert c.post("/api/oauth/register", json={"redirect_uris": ["http://localhost/cb"]}).status_code == 404


def test_oauth_off_keeps_tokens_only(env, monkeypatch):
    from openlakehouse.config import get_settings

    tok = connect(env)
    monkeypatch.setenv("OLH_MCP_OAUTH_ENABLED", "false")
    get_settings.cache_clear()
    c = env["client"]
    assert c.get("/.well-known/oauth-authorization-server").status_code == 404
    r = c.post("/api/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert "resource_metadata" not in r.headers["www-authenticate"]
    assert mcp(env, tok["access_token"]).status_code == 401
    # Session and API tokens still work on /api/mcp.
    assert mcp(env, env["sessions"]["ana"]).status_code == 200


def test_loopback_redirect_matching():
    from openlakehouse.oauth import Client, redirect_allowed

    c = Client("x", "x", ("http://127.0.0.1/callback", "https://app.example/cb", "myapp.example:/cb"), "metadata")
    assert redirect_allowed(c, "http://127.0.0.1:51234/callback")
    assert redirect_allowed(c, "https://app.example/cb")
    assert redirect_allowed(c, "myapp.example:/cb")
    assert not redirect_allowed(c, "https://app.example:8443/cb")
    assert not redirect_allowed(c, "http://127.0.0.1:5/other")
    assert not redirect_allowed(c, "http://localhost:5/callback")
