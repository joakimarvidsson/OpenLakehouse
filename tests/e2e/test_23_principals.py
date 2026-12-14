"""Per-user Polaris principals (ADR-0035) against the running stack.

Interactive catalog access (Data Explorer, SQL editor, MCP) authenticates to Polaris as the caller's own principal
``olh_u_<id>``, with a session scoped to the one principal role matching the caller's effective platform role.
Checked here from both sides: through the API, and directly against the Polaris management and catalog APIs with
the root credentials the e2e container gets.
"""

from __future__ import annotations

import os
import uuid

import httpx
import pytest

from .conftest import POLARIS, login

REALM = {"Polaris-Realm": os.environ.get("OLH_POLARIS_REALM", "OPENLAKEHOUSE")}
M = f"{POLARIS}/api/management/v1"


def _token(cid: str, secret: str, scope: str = "PRINCIPAL_ROLE:ALL") -> httpx.Response:
    return httpx.post(
        f"{POLARIS}/api/catalog/v1/oauth/tokens",
        auth=(cid, secret),
        headers=REALM,
        data={"grant_type": "client_credentials", "scope": scope},
    )


@pytest.fixture(scope="module")
def root() -> dict[str, str]:
    r = _token(os.environ["OLH_POLARIS_ROOT_ID"], os.environ["OLH_POLARIS_ROOT_SECRET"])
    r.raise_for_status()
    return {"Authorization": f"Bearer {r.json()['access_token']}", **REALM}


def roles_of(root, principal: str) -> set[str] | None:
    r = httpx.get(f"{M}/principals/{principal}/principal-roles", headers=root)
    if r.status_code == 404:
        return None
    r.raise_for_status()
    return {x["name"] for x in r.json()["roles"]}


@pytest.fixture(scope="module")
def person(admin, suffix):
    """A fresh engineer, so role changes here do not affect the shared users of other suites."""
    name, pw = f"e2e_pp_{suffix}", f"pw-{uuid.uuid4().hex}"
    u = admin.ok("POST", "/users", json={"username": name, "password": pw, "role": "engineer"})
    return u["id"], login(name, pw)


def test_callers_get_their_own_principal(users, root):
    a = users["analyst"]
    a.ok("GET", "/catalog/namespaces")  # first catalog use creates the principal
    access = a.ok("GET", "/catalog/tables/slv_markets/ohlcv_daily/access")
    me = a.ok("GET", "/auth/me")
    assert access["principal"] == f"olh_u_{me['id']}" and access["principal_role"] == "olh_readers"
    assert roles_of(root, access["principal"]) == {"olh_readers"}
    listed = {p["owner"]: p for p in users["admin"].ok("GET", "/catalog/principals")}
    assert listed[me["username"]]["principal"] == access["principal"]
    assert "secret" not in str(listed)
    assert users["engineer"].get("/catalog/principals").status_code == 403


def test_sql_and_browsing_run_as_the_caller(person, root):
    uid, api = person
    rows = api.ok("POST", "/sql/execute", json={"sql": "SELECT count(*) FROM lakehouse.slv_markets.ohlcv_daily"})
    assert rows["rows"][0][0] > 0
    assert roles_of(root, f"olh_u_{uid}") == {"olh_readers", "olh_writers"}


def test_scoped_session_cannot_use_the_other_role(root):
    """The guarantee per-user principals rely on: a token asked for olh_readers cannot write, even when the
    principal also holds olh_writers."""
    name = f"e2e_scope_{uuid.uuid4().hex[:8]}"
    r = httpx.post(f"{M}/principals", headers=root, json={"principal": {"name": name}})
    r.raise_for_status()
    c = r.json()["credentials"]
    try:
        for role in ("olh_readers", "olh_writers"):
            httpx.put(
                f"{M}/principals/{name}/principal-roles", headers=root, json={"principalRole": {"name": role}}
            ).raise_for_status()
        tok = _token(c["clientId"], c["clientSecret"], "PRINCIPAL_ROLE:olh_readers")
        tok.raise_for_status()
        h = {"Authorization": f"Bearer {tok.json()['access_token']}", **REALM}
        prefix = httpx.get(f"{POLARIS}/api/catalog/v1/config", params={"warehouse": "lakehouse"}, headers=h).json()[
            "overrides"
        ]["prefix"]
        base = f"{POLARIS}/api/catalog/v1/{prefix}"
        assert httpx.get(f"{base}/namespaces", headers=h).status_code == 200
        denied = httpx.post(f"{base}/namespaces", headers=h, json={"namespace": [f"sbx_{name}"]})
        assert denied.status_code == 403, denied.text
    finally:
        httpx.delete(f"{M}/principals/{name}", headers=root)


def test_role_change_and_disable_reach_polaris(admin, person, root):
    uid, api = person
    principal = f"olh_u_{uid}"
    assert roles_of(root, principal) is not None
    admin.ok("PATCH", f"/users/{uid}", json={"role": "analyst"})
    assert roles_of(root, principal) == {"olh_readers"}
    # still works, now read-only through Polaris
    assert api.get("/catalog/namespaces").status_code == 200
    admin.ok("PATCH", f"/users/{uid}", json={"disabled": True})
    assert roles_of(root, principal) is None
    audit = [e for e in admin.ok("GET", "/audit", params={"limit": 100}) if e["action"] == "catalog.principal.delete"]
    assert any(e["resource"] == principal for e in audit)
