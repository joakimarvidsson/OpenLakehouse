"""SCIM provisioning and single logout (ADR-0039) through the running stack and the Keycloak test realm.

scripts/acceptance.sh sets OLH_SCIM_TOKEN (the suite plays the identity provider's SCIM client) and configures
single sign-on against infra/compose/fixtures/keycloak-realm.json, whose client has the workspace's back-channel
logout URL. Without those settings only the "not enabled" behaviour is checked.
"""

from __future__ import annotations

import os
import time

import httpx
import pytest

from .conftest import API, Api
from .test_19_sso import CONFIGURED as SSO
from .test_19_sso import sso_login

SCIM_TOKEN = os.environ.get("OLH_SCIM_TOKEN")
SCIM = f"{API}/scim/v2"
needs_scim = pytest.mark.skipif(not SCIM_TOKEN, reason="OLH_SCIM_TOKEN is not set for this stack")
needs_sso = pytest.mark.skipif(not SSO, reason="OLH_OIDC_ISSUER is not set for this stack")
KEYCLOAK = (os.environ.get("OLH_OIDC_ISSUER") or "").split("/realms/")[0]
REALM = "openlakehouse"


def scim(method: str, path: str, **kw) -> httpx.Response:
    headers = {"Authorization": f"Bearer {SCIM_TOKEN}", "Content-Type": "application/scim+json"}
    return httpx.request(method, f"{SCIM}{path}", headers=headers, timeout=30, **kw)


def _status(token: str) -> int:
    return httpx.get(f"{API}/auth/me", headers={"Authorization": f"Bearer {token}"}, timeout=30).status_code


def test_scim_requires_its_token():
    r = httpx.get(f"{SCIM}/Users", headers={"Authorization": "Bearer wrong"}, timeout=30)
    assert r.status_code == (401 if SCIM_TOKEN else 404)
    assert r.json()["schemas"] == ["urn:ietf:params:scim:api:messages:2.0:Error"]


def share_with_group(admin: Api, eng: Api, member: Api, uid: str) -> None:
    """ADR-0114: Polaris lets the members of a group read a restricted schema, as long as they are in it."""
    ns = "gld_e2e_group"
    group = scim("POST", "/Groups", json={"displayName": "e2e-hr", "members": [{"value": uid}]}).json()["id"]
    share = f"/catalog/restricted-schemas/{ns}/groups/{group}"

    def sql(api: Api, text: str) -> httpx.Response:
        return api.post("/sql/execute", json={"sql": text})

    def move(op: str, **kw) -> None:
        r = scim("PATCH", f"/Groups/{group}", json={"Operations": [{"op": op, **kw}]})
        assert r.status_code == 200, r.text

    assert eng.post("/catalog/namespaces", json={"name": ns}).status_code in (201, 409)
    for text in (f"CREATE TABLE lakehouse.{ns}.pay (pay INTEGER)", f"INSERT INTO lakehouse.{ns}.pay VALUES (4242)"):
        r = sql(eng, text)
        assert r.status_code == 200, r.text
    read = f"SELECT pay FROM lakehouse.{ns}.pay"
    try:
        admin.ok("PUT", f"/catalog/restricted-schemas/{ns}", json={"reason": "e2e"})
        assert sql(member, read).status_code == 403
        assert group in {g["id"] for g in admin.ok("GET", "/catalog/groups")}
        got = admin.ok("PUT", share)
        assert [[g["id"] for g in r["groups"]] for r in got if r["name"] == ns] == [[group]]
        assert sql(member, read).json()["rows"] == [[4242]]
        move("remove", path=f'members[value eq "{uid}"]')
        assert sql(member, read).status_code == 403
        assert sql(member, "SELECT 1 AS n").status_code == 200  # still an analyst
        move("add", path="members", value=[{"value": uid}])
        assert sql(member, read).json()["rows"] == [[4242]]
        admin.ok("DELETE", share)
        assert sql(member, read).status_code == 403
    finally:
        scim("DELETE", f"/Groups/{group}")
        admin.delete(f"/catalog/restricted-schemas/{ns}")
        sql(eng, f"DROP TABLE IF EXISTS lakehouse.{ns}.pay")


@needs_scim
@needs_sso
def test_provision_bind_on_sso_and_deprovision(admin, users):
    created = scim("POST", "/Users", json={"userName": "sso-scim", "externalId": "kc-sso-scim", "active": True})
    assert created.status_code == 201, created.text
    uid = created.json()["id"]
    assert admin.ok("GET", "/users") and {u["username"]: u for u in admin.ok("GET", "/users")}["sso-scim"]["disabled"]
    group = scim("POST", "/Groups", json={"displayName": "olh-analysts", "members": [{"value": uid}]})
    if group.status_code == 409:  # re-run against the same stack: the group exists, add the member
        gid = scim("GET", "/Groups", params={"filter": 'displayName eq "olh-analysts"'}).json()["Resources"][0]["id"]
        ops = [{"op": "add", "path": "members", "value": [{"value": uid}]}]
        group = scim("PATCH", f"/Groups/{gid}", json={"Operations": ops})
    assert group.status_code in (200, 201), group.text
    listed = {u["username"]: u for u in admin.ok("GET", "/users")}["sso-scim"]
    assert not listed["disabled"] and listed["role"] == "analyst"

    # The first single sign-on lands on the provisioned account (same id), not a new one.
    token = sso_login("sso-scim", "sso-scim-pw")["sso_token"]
    me = Api(token).ok("GET", "/auth/me")
    assert me["id"] == uid and me["role"] == "analyst"
    share_with_group(admin, users["engineer"], Api(token), uid)

    # Deactivation in the provider ends the session at once.
    ops = [{"op": "replace", "path": "active", "value": False}]
    assert scim("PATCH", f"/Users/{uid}", json={"Operations": ops}).json()["active"] is False
    assert _status(token) == 401
    assert scim("DELETE", f"/Users/{uid}").status_code == 204
    assert scim("GET", f"/Users/{uid}").status_code == 404
    actions = {e["action"] for e in admin.ok("GET", "/audit", params={"limit": 1000}) if e["resource"] == uid}
    assert {"scim.user.create", "scim.user.access", "scim.user.delete"} <= actions


@needs_sso
def test_sign_out_everywhere_returns_the_provider_logout():
    t1 = sso_login("sso-engineer", "sso-engineer-pw")["sso_token"]
    t2 = sso_login("sso-engineer", "sso-engineer-pw")["sso_token"]
    out = Api(t1).ok("POST", "/auth/logout")
    assert out["end_session_url"].startswith(f"{KEYCLOAK}/realms/{REALM}/protocol/openid-connect/logout?")
    assert _status(t1) == 401 and _status(t2) == 401


@needs_sso
def test_provider_logout_reaches_the_workspace_over_the_back_channel():
    token = sso_login("sso-analyst", "sso-analyst-pw")["sso_token"]
    assert _status(token) == 200
    # An administrator ends the user's sessions in Keycloak; Keycloak posts a logout token to the workspace.
    with httpx.Client(base_url=KEYCLOAK, timeout=30) as kc:
        adm = kc.post(
            "/realms/master/protocol/openid-connect/token",
            data={
                "grant_type": "password",
                "client_id": "admin-cli",
                "username": "fixture-admin",
                "password": "fixture-admin-pw-not-for-production",  # pragma: allowlist secret
            },
        )
        assert adm.status_code == 200, adm.text
        h = {"Authorization": f"Bearer {adm.json()['access_token']}"}
        users = kc.get(f"/admin/realms/{REALM}/users", params={"username": "sso-analyst", "exact": "true"}, headers=h)
        r = kc.post(f"/admin/realms/{REALM}/users/{users.json()[0]['id']}/logout", headers=h)
        assert r.status_code == 204, r.text
    deadline = time.monotonic() + 30
    while _status(token) != 401 and time.monotonic() < deadline:
        time.sleep(1)
    assert _status(token) == 401
    # Signing in again works.
    assert _status(sso_login("sso-analyst", "sso-analyst-pw")["sso_token"]) == 200
