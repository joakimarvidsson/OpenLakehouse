"""Restricted schemas that are shared with a group from the identity provider (ADR-0114). That Polaris enforces it is
tested on the running stack (``tests/e2e/test_26_restricted.py``)."""

from __future__ import annotations

import pytest
from openlakehouse.config import get_settings
from openlakehouse.lakehouse import principals
from test_dashboards import client, lake  # noqa: F401 - fixtures
from test_restricted import polaris  # noqa: F401 - fixture
from test_schema_shares import ROLE, URL, _scope, people  # noqa: F401 - fixture
from test_scim import TOKEN

OPEN = "PRINCIPAL_ROLE:olh_readers"
SHARED = f"{OPEN} PRINCIPAL_ROLE:{ROLE}"


@pytest.fixture
def hr(client, people, control_db, monkeypatch):  # noqa: F811
    """A shared group that ann is in and vic is not."""
    monkeypatch.setenv("OLH_SCIM_TOKEN", TOKEN)
    monkeypatch.setenv("OLH_OIDC_DEFAULT_ROLE", "analyst")
    get_settings.cache_clear()
    with control_db.session_scope() as s:
        for u in s.query(control_db.User).filter(control_db.User.username.in_(["ann", "vic"])):
            u.scim_active = True
        s.commit()

    def scim(method, path, **body):
        r = client.request(method, f"/api/scim/v2{path}", json=body, headers={"Authorization": f"Bearer {TOKEN}"})
        return r

    root = client.as_("root", "admin")
    gid = scim("POST", "/Groups", displayName="HR team", members=[{"value": "id-ann"}]).json()["id"]
    r = root.put(f"{URL}/gld_hr/groups/{gid}")
    assert r.status_code == 200, r.text
    assert r.json()[0]["groups"] == [{"id": gid, "name": "HR team", "members": 1}] and r.json()[0]["people"] == []
    forgotten: list[str] = []
    monkeypatch.setattr(principals, "_forget_hooks", [forgotten.append])
    yield scim, gid, root, forgotten
    get_settings.cache_clear()


def _patch(scim, gid, *ops):
    return scim("PATCH", f"/Groups/{gid}", Operations=list(ops))


def test_members_read_the_schema_and_others_do_not(hr, polaris, people):  # noqa: F811
    assert polaris.roles == {ROLE}
    assert _scope() == SHARED and people.principals["olh_u_id-ann"] == {"olh_readers", ROLE}
    assert _scope(shares=False) == OPEN  # the assistant, connected apps, notebooks, tokens
    assert _scope("vic", "viewer") == OPEN


def test_the_access_follows_the_membership(hr, people):  # noqa: F811
    scim, gid, _, forgotten = hr
    _scope(), _scope("vic")
    assert _patch(scim, gid, {"op": "add", "path": "members", "value": [{"value": "id-vic"}]}).status_code == 200
    assert forgotten == ["id-vic"]  # an open session is replaced by one with the new role
    assert _scope("vic") == SHARED

    forgotten.clear()
    _patch(scim, gid, {"op": "remove", "path": 'members[value eq "id-ann"]'})
    assert "id-ann" in forgotten and _scope() == OPEN
    assert people.principals["olh_u_id-ann"] == {"olh_readers"} and _scope("vic") == SHARED


def test_leaving_ends_open_sessions_even_when_something_fails(hr, people, monkeypatch):  # noqa: F811
    scim, gid, _, forgotten = hr
    _scope()

    def broken(*a):
        raise RuntimeError("Polaris is down")

    monkeypatch.setattr(people, "revoke_principal_role", broken)
    leave = {"op": "remove", "path": 'members[value eq "id-ann"]'}
    # The second operation is refused, but the first one holds.
    r = _patch(scim, gid, leave, {"op": "add", "path": "members", "value": [{"value": "nobody"}]})
    assert r.status_code == 400
    assert forgotten == ["id-ann"] and _scope() == OPEN


def test_a_deleted_group_gives_nothing(hr, control_db, polaris, people):  # noqa: F811
    scim, gid, root, forgotten = hr
    _scope()
    assert scim("DELETE", f"/Groups/{gid}").status_code == 204
    assert _scope() == OPEN and "id-ann" in forgotten and people.principals["olh_u_id-ann"] == {"olh_readers"}
    with control_db.session_scope() as s:
        assert s.query(control_db.SchemaGroupShare).count() == 0
    assert root.get(URL).json()[0]["groups"] == [] and root.get("/api/catalog/groups").json() == []


def test_stopping_keeps_what_a_person_has_of_their_own(hr, polaris):  # noqa: F811
    _, gid, root, _ = hr
    root.put(f"{URL}/gld_hr/people/ann")
    assert root.delete(f"{URL}/gld_hr/groups/{gid}").json()[0]["groups"] == []
    assert _scope() == SHARED and polaris.roles == {ROLE}
    assert root.delete(f"{URL}/gld_hr/groups/{gid}").status_code == 404
    root.delete(f"{URL}/gld_hr/people/ann")
    assert _scope() == OPEN and polaris.roles == set()


def test_lifting_the_restriction_ends_it(hr):
    _, _, root, _ = hr
    root.delete(f"{URL}/gld_hr")
    assert _scope() == OPEN and root.put(f"{URL}/gld_hr", json={}).json()[0]["groups"] == []


def test_only_admins_share_with_groups(hr, client):  # noqa: F811
    _, gid, _, _ = hr
    eve = client.as_("eve", "engineer")
    assert eve.get("/api/catalog/groups").status_code == 403
    assert eve.put(f"{URL}/gld_hr/groups/{gid}").status_code == 403
    assert eve.delete(f"{URL}/gld_hr/groups/{gid}").status_code == 403
    root = client.as_("root", "admin")
    assert root.put(f"{URL}/gld_hr/groups/nope").status_code == 404
    assert root.put(f"{URL}/gld_open/groups/{gid}").status_code == 404
