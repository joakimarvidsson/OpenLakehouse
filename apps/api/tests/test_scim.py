"""SCIM 2.0 provisioning (ADR-0039): users and groups pushed by an identity provider, roles from groups,
deprovisioning that ends sessions, and the protocol's error and list formats."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

TOKEN = "scim-test-bearer-0123456789abcdef"  # noqa: S105  # pragma: allowlist secret
MEDIA = "application/scim+json"


@pytest.fixture
def c(control_db, monkeypatch):
    from openlakehouse.config import get_settings
    from openlakehouse.lakehouse import principals
    from openlakehouse.main import create_app

    monkeypatch.setenv("OLH_SCIM_TOKEN", TOKEN)
    get_settings.cache_clear()
    calls: list[tuple[str, str | None]] = []
    monkeypatch.setattr(principals, "access_changed", lambda uid, name, role: calls.append((name, role)))
    client = TestClient(create_app(run_startup=False), base_url="https://workspace.test")
    client.headers["Authorization"] = f"Bearer {TOKEN}"
    client.principal_calls = calls  # type: ignore[attr-defined]
    yield client
    get_settings.cache_clear()


def _user(c, username="ada", **extra):
    body = {"schemas": ["urn:ietf:params:scim:schemas:core:2.0:User"], "userName": username, **extra}
    r = c.post("/api/scim/v2/Users", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def _group(c, name, members=()):
    r = c.post("/api/scim/v2/Groups", json={"displayName": name, "members": [{"value": m} for m in members]})
    assert r.status_code == 201, r.text
    return r.json()


def _db_user(uid):
    from openlakehouse.db import User, session_scope

    with session_scope() as db:
        u = db.get(User, uid)
        db.expunge(u)
        return u


def _patch(c, path, ops):
    return c.patch(path, json={"schemas": ["urn:ietf:params:scim:api:messages:2.0:PatchOp"], "Operations": ops})


def test_disabled_without_token_and_auth_required(control_db, monkeypatch):
    from openlakehouse.config import get_settings
    from openlakehouse.main import create_app

    monkeypatch.delenv("OLH_SCIM_TOKEN", raising=False)
    get_settings.cache_clear()
    client = TestClient(create_app(run_startup=False))
    r = client.get("/api/scim/v2/Users", headers={"Authorization": "Bearer anything"})
    assert r.status_code == 404 and r.headers["content-type"].startswith(MEDIA)

    monkeypatch.setenv("OLH_SCIM_TOKEN", TOKEN)
    get_settings.cache_clear()
    for h in ({}, {"Authorization": "Bearer wrong"}, {"Authorization": f"Basic {TOKEN}"}):
        r = client.get("/api/scim/v2/Users", headers=h)
        assert r.status_code == 401
        assert r.json()["schemas"] == ["urn:ietf:params:scim:api:messages:2.0:Error"] and r.json()["status"] == "401"
    # A workspace session token is not a SCIM credential.
    from openlakehouse.db import User, session_scope
    from openlakehouse.security import hash_password, issue_token

    with session_scope() as db:
        admin = User(username="root", display_name="root", role="admin", password_hash=hash_password("r" * 12))
        db.add(admin)
        db.commit()
        tok = issue_token(admin)[0]
    assert client.get("/api/scim/v2/Users", headers={"Authorization": f"Bearer {tok}"}).status_code == 401
    get_settings.cache_clear()


def test_discovery(c):
    spc = c.get("/api/scim/v2/ServiceProviderConfig").json()
    assert spc["patch"]["supported"] and not spc["bulk"]["supported"] and spc["filter"]["supported"]
    types = c.get("/api/scim/v2/ResourceTypes").json()
    assert {t["id"] for t in types["Resources"]} == {"User", "Group"}
    assert c.get("/api/scim/v2/Schemas").status_code == 200


def test_user_lifecycle_and_roles_follow_groups(c):
    u = _user(c, "ada", externalId="ext-1", name={"givenName": "Ada", "familyName": "L"})
    assert u["userName"] == "ada" and u["displayName"] == "Ada L" and u["active"] is True
    assert u["externalId"] == "ext-1" and u["meta"]["location"].endswith(f"/Users/{u['id']}")
    # No group, no default role: the account exists but cannot sign in.
    row = _db_user(u["id"])
    assert row.disabled and row.auth_source == "oidc" and row.password_hash == "!sso"  # noqa: S105

    g = _group(c, "olh-analysts", [u["id"]])
    assert [m["value"] for m in g["members"]] == [u["id"]]
    row = _db_user(u["id"])
    assert not row.disabled and row.role == "analyst"
    assert ("ada", "analyst") in c.principal_calls

    # The highest mapped role wins.
    eng = _group(c, "olh-engineers")
    assert (
        _patch(
            c, f"/api/scim/v2/Groups/{eng['id']}", [{"op": "add", "path": "members", "value": [{"value": u["id"]}]}]
        ).status_code
        == 200
    )
    assert _db_user(u["id"]).role == "engineer"
    got = c.get(f"/api/scim/v2/Users/{u['id']}").json()
    assert {x["display"] for x in got["groups"]} == {"olh-analysts", "olh-engineers"} and got["roles"][0][
        "value"
    ] == "engineer"

    # Remove from the engineers group by filter path: back to analyst.
    r = _patch(c, f"/api/scim/v2/Groups/{eng['id']}", [{"op": "remove", "path": f'members[value eq "{u["id"]}"]'}])
    assert r.status_code == 200 and r.json()["members"] == []
    assert _db_user(u["id"]).role == "analyst"

    # Filters, paging.
    _user(c, "bob")
    lst = c.get("/api/scim/v2/Users", params={"filter": 'userName eq "ADA"'}).json()
    assert lst["totalResults"] == 1 and lst["Resources"][0]["id"] == u["id"]
    assert c.get("/api/scim/v2/Users", params={"filter": 'externalId eq "ext-1"'}).json()["totalResults"] == 1
    page = c.get("/api/scim/v2/Users", params={"startIndex": 2, "count": 1}).json()
    assert page["totalResults"] == 2 and page["itemsPerPage"] == 1 and page["startIndex"] == 2
    bad = c.get("/api/scim/v2/Users", params={"filter": 'emails co "x"'})
    assert bad.status_code == 400 and bad.json()["scimType"] == "invalidFilter"


def test_deactivate_ends_sessions_and_delete_deprovisions(c):
    from openlakehouse.db import User as U
    from openlakehouse.db import session_scope
    from openlakehouse.security import issue_token

    u = _user(c, "grace")
    _group(c, "olh-viewers", [u["id"]])
    with session_scope() as db:
        tok = issue_token(db.get(U, u["id"]))[0]
    me = {"Authorization": f"Bearer {tok}"}
    assert c.get("/api/auth/me", headers=me).status_code == 200

    # Okta / Entra deactivate with PATCH replace active=false (Entra sends the string "False").
    r = _patch(c, f"/api/scim/v2/Users/{u['id']}", [{"op": "replace", "path": "active", "value": "False"}])
    assert r.status_code == 200 and r.json()["active"] is False
    assert c.get("/api/auth/me", headers=me).status_code == 401
    assert ("grace", None) in c.principal_calls
    # Reactivation enables the account; the old session stays ended.
    r = _patch(c, f"/api/scim/v2/Users/{u['id']}", [{"op": "replace", "value": {"active": True}}])
    assert r.json()["active"] is True and not _db_user(u["id"]).disabled
    assert c.get("/api/auth/me", headers=me).status_code == 401

    assert c.delete(f"/api/scim/v2/Users/{u['id']}").status_code == 204
    assert c.get(f"/api/scim/v2/Users/{u['id']}").status_code == 404
    row = _db_user(u["id"])
    assert row.disabled and row.username == "grace"  # kept for the audit trail
    assert c.get("/api/scim/v2/Groups").json()["Resources"][0]["members"] == []
    # The name stays taken (no takeover of the audit identity).
    assert c.post("/api/scim/v2/Users", json={"userName": "grace"}).status_code == 409


def test_never_takes_over_local_accounts(c):
    from openlakehouse.db import User, session_scope
    from openlakehouse.security import hash_password

    with session_scope() as db:
        db.add(User(username="root", display_name="root", role="admin", password_hash=hash_password("r" * 12)))
        db.commit()
        root_id = db.query(User).filter_by(username="root").one().id
    r = c.post("/api/scim/v2/Users", json={"userName": "ROOT"})
    assert r.status_code == 409 and r.json()["scimType"] == "uniqueness"
    assert c.get(f"/api/scim/v2/Users/{root_id}").status_code == 404
    assert c.delete(f"/api/scim/v2/Users/{root_id}").status_code == 404
    g = _group(c, "olh-admins")
    r = _patch(c, f"/api/scim/v2/Groups/{g['id']}", [{"op": "add", "path": "members", "value": [{"value": root_id}]}])
    assert r.status_code == 400
    # Renaming a SCIM user onto a local account's name is refused too.
    u = _user(c, "eve")
    r = c.put(f"/api/scim/v2/Users/{u['id']}", json={"userName": "root", "active": True})
    assert r.status_code == 409


def test_group_rename_replace_and_delete_recompute_roles(c, monkeypatch):
    from openlakehouse.config import get_settings

    a, b = _user(c, "a1"), _user(c, "b1")
    g = _group(c, "staff", [a["id"], b["id"]])
    assert _db_user(a["id"]).disabled  # "staff" maps to no role
    # Rename onto a mapped group name: both get the role.
    r = _patch(c, f"/api/scim/v2/Groups/{g['id']}", [{"op": "replace", "value": {"displayName": "olh-analysts"}}])
    assert r.status_code == 200
    assert _db_user(a["id"]).role == "analyst" and not _db_user(b["id"]).disabled
    # PUT replaces membership: b drops out and loses access.
    r = c.put(f"/api/scim/v2/Groups/{g['id']}", json={"displayName": "olh-analysts", "members": [{"value": a["id"]}]})
    assert [m["value"] for m in r.json()["members"]] == [a["id"]]
    assert _db_user(b["id"]).disabled
    # Default role applies when no group maps.
    monkeypatch.setenv("OLH_OIDC_DEFAULT_ROLE", "viewer")
    get_settings.cache_clear()
    assert c.delete(f"/api/scim/v2/Groups/{g['id']}").status_code == 204
    row = _db_user(a["id"])
    assert not row.disabled and row.role == "viewer"
    assert c.get(f"/api/scim/v2/Groups/{g['id']}").status_code == 404


def test_errors_are_scim_shaped(c):
    r = c.post("/api/scim/v2/Users", content=b"not json", headers={"Content-Type": MEDIA})
    assert r.status_code == 400 and r.json()["scimType"] == "invalidSyntax"
    assert c.post("/api/scim/v2/Users", json={"userName": "bad name!"}).json()["scimType"] == "invalidValue"
    assert c.post("/api/scim/v2/Users", json={}).status_code == 400
    u = _user(c, "x1")
    assert _patch(c, f"/api/scim/v2/Users/{u['id']}", []).status_code == 400
    assert _patch(c, f"/api/scim/v2/Users/{u['id']}", [{"op": "frobnicate"}]).status_code == 400
    # Unknown attributes (emails, title) are accepted and ignored.
    r = _patch(c, f"/api/scim/v2/Users/{u['id']}", [{"op": "replace", "path": "title", "value": "Dr"}])
    assert r.status_code == 200
    assert c.get("/api/scim/v2/Users/nope").status_code == 404
    _group(c, "dup")
    assert c.post("/api/scim/v2/Groups", json={"displayName": "dup"}).status_code == 409
