"""Restricted schemas that are shared with people (ADR-0110). That Polaris enforces it, and only for them, is tested on
the running stack (``tests/e2e/test_26_restricted.py``)."""

from __future__ import annotations

import pytest
from openlakehouse.lakehouse import principals, restricted
from openlakehouse.lakehouse.polaris import READER_DATA_PRIVILEGES
from openlakehouse.routers import catalog as routes
from openlakehouse.security import Principal
from test_dashboards import client, lake  # noqa: F401 - fixtures
from test_principals import FakePolaris as FakePrincipals
from test_restricted import polaris  # noqa: F401 - fixture

URL = "/api/catalog/restricted-schemas"
ROLE = "olh_schema_gld_hr"


@pytest.fixture
def people(control_db, polaris, client, monkeypatch):  # noqa: F811
    fake = FakePrincipals()
    monkeypatch.setattr(principals, "PolarisAdmin", lambda: fake)
    monkeypatch.setattr(routes, "user_principals_enabled", lambda: True)
    with control_db.session_scope() as s:
        for name, role in (("ann", "analyst"), ("vic", "viewer"), ("eve", "engineer")):
            if not s.query(control_db.User).filter_by(username=name).count():
                s.add(control_db.User(id=f"id-{name}", username=name, password_hash="x", role=role))  # noqa: S106
        s.commit()
    assert client.as_("root", "admin").put(f"{URL}/gld_hr", json={}).status_code == 200
    return fake


def _scope(name="ann", role="analyst", shares=True, access="read"):
    return principals.credential_for(Principal(f"id-{name}", name, role, shares=shares), access).scope


def test_a_share_gives_a_role_that_reads_only_that_schema(client, polaris, people, control_db):  # noqa: F811
    assert _scope() == "PRINCIPAL_ROLE:olh_readers"
    r = client.as_("root", "admin").put(f"{URL}/gld_hr/people/ann")
    assert r.status_code == 200, r.text
    assert [(x["name"], x["people"], x["enforced"]) for x in r.json()] == [("gld_hr", ["ann"], True)]
    assert polaris.roles == {ROLE} and polaris.readable() == {"gld_markets"}  # nothing more for other readers
    for catalog in ("lakehouse", "lakehouse_dev", "lakehouse_test"):
        assert polaris.of_role[catalog, ROLE] == {("gld_hr", x) for x in READER_DATA_PRIVILEGES}

    assert _scope() == f"PRINCIPAL_ROLE:olh_readers PRINCIPAL_ROLE:{ROLE}"
    assert people.principals["olh_u_id-ann"] == {"olh_readers", ROLE}
    assert _scope(shares=False) == "PRINCIPAL_ROLE:olh_readers"  # the assistant, connected apps, notebooks, tokens
    assert _scope("vic", "viewer") == "PRINCIPAL_ROLE:olh_readers"
    assert people.principals["olh_u_id-vic"] == {"olh_readers"}
    assert _scope(role="engineer", access="write") == "PRINCIPAL_ROLE:olh_writers"
    assert restricted.sync() == 0  # nothing left to do
    with control_db.session_scope() as s:
        assert "catalog.schema.share" in {a.action for a in s.query(control_db.AuditEvent)}


def test_taking_it_away_works_even_when_polaris_does_not_answer(client, polaris, people, monkeypatch):  # noqa: F811
    root = client.as_("root", "admin")
    root.put(f"{URL}/gld_hr/people/ann")
    _scope()

    def broken(*a):
        raise RuntimeError("Polaris is down")

    with monkeypatch.context() as m:
        m.setattr(people, "revoke_principal_role", broken)
        assert root.delete(f"{URL}/gld_hr/people/ann").json()[0]["people"] == []
        assert _scope() == "PRINCIPAL_ROLE:olh_readers"  # the session does not ask for it
    assert polaris.roles == set() and (("lakehouse", ROLE) not in polaris.of_role)

    # Shared again, the role is new in Polaris, so it has to be assigned again.
    people.principals["olh_u_id-ann"] = {"olh_readers"}
    root.put(f"{URL}/gld_hr/people/ann")
    assert ROLE in _scope() and ROLE in people.principals["olh_u_id-ann"]

    root.put(f"{URL}/gld_hr/people/vic")
    assert root.delete(f"{URL}/gld_hr/people/ann").json()[0]["people"] == ["vic"]
    assert people.principals["olh_u_id-ann"] == {"olh_readers"} and polaris.roles == {ROLE}


def test_a_role_change_keeps_a_share_and_drops_the_rest(client, people):  # noqa: F811
    client.as_("root", "admin").put(f"{URL}/gld_hr/people/ann")
    _scope(role="engineer", access="write")
    _scope()
    principals.sync_role("id-ann", "analyst")
    assert people.principals["olh_u_id-ann"] == {"olh_readers", ROLE}


def test_lifting_a_restriction_ends_its_shares(client, polaris, people):  # noqa: F811
    root = client.as_("root", "admin")
    root.put(f"{URL}/gld_hr/people/ann")
    assert root.delete(f"{URL}/gld_hr").json() == [] and polaris.roles == set()
    assert _scope() == "PRINCIPAL_ROLE:olh_readers"
    assert root.put(f"{URL}/gld_hr", json={}).json()[0]["people"] == []


def test_a_schema_that_is_made_later_is_shared_then(client, polaris, people):  # noqa: F811
    root = client.as_("root", "admin")
    root.put(f"{URL}/gld_later", json={})
    root.put(f"{URL}/gld_later/people/ann")
    assert polaris.of_role == {} and polaris.roles == {"olh_schema_gld_later"}
    polaris.schemas.append("gld_later")
    assert restricted.sync() > 0
    assert ("gld_later", "TABLE_READ_DATA") in polaris.of_role["lakehouse", "olh_schema_gld_later"]


def test_who_may_share_and_with_whom(client, people, monkeypatch):  # noqa: F811
    for name, role in (("ann", "analyst"), ("eve", "engineer")):
        assert client.as_(name, role).put(f"{URL}/gld_hr/people/ann").status_code == 403
        assert client.delete(f"{URL}/gld_hr/people/ann").status_code == 403
    root = client.as_("root", "admin")
    assert root.put(f"{URL}/gld_open/people/ann").status_code == 404
    assert root.put(f"{URL}/gld_hr/people/nobody").status_code == 404
    assert root.delete(f"{URL}/gld_hr/people/ann").status_code == 404
    r = root.put(f"{URL}/gld_hr/people/eve")
    assert r.status_code == 409 and "can read gld_hr already" in r.json()["detail"]
    monkeypatch.setattr(routes, "user_principals_enabled", lambda: False)
    assert root.put(f"{URL}/gld_hr/people/ann").status_code == 409


def test_only_a_person_who_signed_in_reads_what_was_shared(control_db, monkeypatch):
    """Tools give their results to a model, so they never get it, whoever asks."""
    from dataclasses import replace

    from openlakehouse.routers import mcp

    assert Principal("a", "a", "analyst").shares is False
    seen = []
    tool = replace(mcp.TOOLS["list_metrics"], fn=lambda p, a: seen.append(p.shares) or {})
    monkeypatch.setitem(mcp.TOOLS, "list_metrics", tool)
    mcp.call_tool(Principal("a", "a", "analyst", shares=True), {"name": "list_metrics", "arguments": {}})
    assert seen == [False] and mcp.reader(Principal("a", "a", "analyst", shares=True)).shares is False
