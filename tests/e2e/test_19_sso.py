"""Single sign-on (ADR-0032) through the running stack and the Keycloak test realm.

scripts/acceptance.sh configures OLH_OIDC_* against infra/compose/fixtures/keycloak-realm.json, which
scripts/test-e2e.sh starts. Without it (a stack without SSO) only the "not configured" behaviour is checked.
"""

from __future__ import annotations

import html
import os
import re
from urllib.parse import parse_qs, unquote, urlsplit

import httpx
import pytest

from .conftest import API, Api

CONFIGURED = bool(os.environ.get("OLH_OIDC_ISSUER"))
needs_sso = pytest.mark.skipif(not CONFIGURED, reason="OLH_OIDC_ISSUER is not set for this stack")
ORIGIN = API.removesuffix("/api")


def _keycloak_form(authorize_url: str, username: str, password: str) -> str:
    """Fill Keycloak's login form like a browser would; return where it sends the browser next."""
    with httpx.Client(follow_redirects=True, timeout=60) as b:
        page = b.get(authorize_url)
        assert page.status_code == 200, page.text[:500]
        form = re.search(r'<form[^>]*id="kc-form-login"[^>]*>', page.text, re.S)
        assert form, page.text[:2000]
        action = html.unescape(re.search(r'action="([^"]+)"', form.group(0)).group(1))
        # Keycloak marks its cookies Secure; over the fixture's plain HTTP send them back explicitly.
        jar = "; ".join(f"{c.name}={c.value}" for c in b.cookies.jar)
        r = b.post(
            action,
            data={"username": username, "password": password, "credentialId": ""},
            headers={"Cookie": jar},
            follow_redirects=False,
        )
        assert r.status_code == 302, r.text[:1000]
        return r.headers["location"]


def sso_login(username: str, password: str, next_path: str = "/catalog") -> dict[str, str]:
    """The whole browser round trip: workspace -> Keycloak -> workspace callback -> login page fragment."""
    with httpx.Client(base_url=ORIGIN, follow_redirects=False, timeout=60) as browser:
        start = browser.get("/api/auth/oidc/login", params={"next": next_path})
        assert start.status_code == 303, start.text
        back = _keycloak_form(start.headers["location"], username, password)
        assert back.startswith(f"{ORIGIN}/api/auth/oidc/callback?"), back
        done = browser.get(back)
        assert done.status_code == 303, done.text
        assert done.headers["cache-control"] == "no-store"
        loc = urlsplit(done.headers["location"])
        assert loc.path == "/login" and not loc.query
        return {k: unquote(v[0]) for k, v in parse_qs(loc.fragment).items()}


def test_config_is_public():
    cfg = httpx.get(f"{API}/auth/oidc/config", timeout=30).json()
    assert cfg["enabled"] is CONFIGURED
    if not CONFIGURED:
        assert httpx.get(f"{API}/auth/oidc/login", timeout=30).status_code == 404


@needs_sso
def test_groups_map_to_roles_and_the_token_works(admin):
    out = sso_login("sso-analyst", "sso-analyst-pw")
    assert out["next"] == "/catalog" and "sso_error" not in out
    me = Api(out["sso_token"]).ok("GET", "/auth/me")
    assert me["username"] == "sso-analyst" and me["role"] == "analyst"
    # Highest of several groups wins (olh-engineers + olh-viewers).
    eng = Api(sso_login("sso-engineer", "sso-engineer-pw")["sso_token"])
    assert eng.ok("GET", "/auth/me")["role"] == "engineer"
    listed = {u["username"]: u for u in admin.ok("GET", "/users")}
    assert listed["sso-analyst"]["auth_source"] == "oidc" and listed["sso-analyst"]["last_login_at"]
    actions = {e["action"] for e in admin.ok("GET", "/audit", params={"limit": 1000}) if e["username"] == "sso-analyst"}
    assert {"auth.sso.provision", "auth.login"} <= actions


@needs_sso
def test_user_without_a_mapped_group_is_refused():
    out = sso_login("sso-outsider", "sso-outsider-pw")
    assert "sso_token" not in out and out["sso_error"]


@needs_sso
def test_sso_accounts_have_no_password_and_roles_follow_the_idp(admin):
    sso_login("sso-analyst", "sso-analyst-pw")
    r = httpx.post(f"{API}/auth/login", json={"username": "sso-analyst", "password": "!sso"}, timeout=30)
    assert r.status_code == 401
    uid = {u["username"]: u["id"] for u in admin.ok("GET", "/users")}["sso-analyst"]
    assert admin.patch(f"/users/{uid}", json={"role": "admin"}).status_code == 422
    assert admin.patch(f"/users/{uid}", json={"password": "x" * 16}).status_code == 422
    # Disabling is the workspace's own control and survives the next sign-in.
    admin.ok("PATCH", f"/users/{uid}", json={"disabled": True})
    try:
        assert "sso_error" in sso_login("sso-analyst", "sso-analyst-pw")
    finally:
        admin.ok("PATCH", f"/users/{uid}", json={"disabled": False})
    assert "sso_token" in sso_login("sso-analyst", "sso-analyst-pw")


@needs_sso
def test_a_forged_callback_is_refused():
    with httpx.Client(base_url=ORIGIN, follow_redirects=False, timeout=60) as attacker:
        r = attacker.get("/api/auth/oidc/callback", params={"code": "stolen", "state": "guess"})
        assert r.status_code == 303
        assert "sso_error" in urlsplit(r.headers["location"]).fragment
