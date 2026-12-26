"""Restricted schemas (ADR-0086): what readers are granted, who may change it, and what they get to see instead.
That Polaris enforces the grants is tested on the running stack (``tests/e2e/test_26_restricted.py``)."""

from __future__ import annotations

import duckdb
import pytest
from openlakehouse.lakehouse import restricted
from openlakehouse.lakehouse.polaris import READER_DATA_PRIVILEGES
from test_dashboards import _create, client, lake  # noqa: F401 - fixtures

ROLE = "lakehouse_reader"


class FakePolaris:
    """Keeps grants per catalog, as (schema or None for the whole catalog, privilege)."""

    def __init__(self):
        self.grants: dict[str, set[tuple[str | None, str]]] = {}
        self.log: list[tuple] = []
        self.down = False
        self.roles: set[str] = set()  # of principals
        self.of_role: dict[tuple[str, str], set[tuple[str, str]]] = {}  # catalog, role: schema, privilege
        self.assigned: set[tuple[str, str]] = set()

    def _of(self, catalog):
        if self.down:
            raise RuntimeError("Polaris is down")
        return self.grants.setdefault(catalog, {(None, p) for p in ["NAMESPACE_LIST", *READER_DATA_PRIVILEGES]})

    def list_principal_roles(self):
        return ["olh_readers", *self.roles]

    def ensure_principal_role(self, name):
        self.roles.add(name)

    def delete_principal_role(self, name):
        self.roles.discard(name)

    def ensure_catalog_role(self, catalog, name):
        self.of_role.setdefault((catalog, name), set())

    def delete_catalog_role(self, catalog, name):
        self.of_role.pop((catalog, name), None)

    def assign_catalog_role(self, role, catalog, catalog_role):
        assert role == catalog_role and (catalog, role) in self.of_role and role in self.roles
        self.assigned.add((catalog, role))

    def list_grants(self, catalog, role):
        if role != ROLE:
            return [{"type": "namespace", "namespace": [ns], "privilege": p} for ns, p in self.of_role[catalog, role]]
        return [
            {"type": "catalog", "privilege": p}
            if ns is None
            else {"type": "namespace", "namespace": [ns], "privilege": p}
            for ns, p in self._of(catalog)
        ]

    def _change(self, op, catalog, ns, priv):
        self.log.append((op, catalog, ns, priv))
        getattr(self._of(catalog), op)((ns, priv))

    def grant_catalog_privilege(self, catalog, role, priv):
        self._change("add", catalog, None, priv)

    def revoke_catalog_privilege(self, catalog, role, priv):
        self._change("discard", catalog, None, priv)

    def grant_namespace_privilege(self, catalog, role, ns, priv):
        if role != ROLE:
            assert (catalog, role) in self.assigned
            self.of_role[catalog, role].add((ns, priv))
            return
        self._change("add", catalog, ns, priv)

    def revoke_namespace_privilege(self, catalog, role, ns, priv):
        self._change("discard", catalog, ns, priv)

    def readable(self, catalog="lakehouse"):
        """The schemas readers can read, or None for all of them."""
        g = self._of(catalog)
        return None if (None, "TABLE_READ_DATA") in g else {ns for ns, p in g if ns and p == "TABLE_READ_DATA"}


@pytest.fixture
def polaris(control_db, monkeypatch):
    fake = FakePolaris()
    fake.schemas = ["gld_hr", "gld_markets"]
    monkeypatch.setattr(restricted, "PolarisAdmin", lambda: fake)
    monkeypatch.setattr(restricted, "_schemas", lambda env: list(fake.schemas))
    return fake


def _restrict(db, *names):
    with db.session_scope() as s:
        s.query(db.RestrictedSchema).delete()
        s.add_all(db.RestrictedSchema(name=n, reason="", created_by="root") for n in names)
        s.commit()


def test_nothing_changes_while_nothing_is_restricted(polaris):
    assert restricted.sync() == restricted.sync(force=True) == 0
    assert polaris.readable() is None and polaris.log == [] and restricted.enforced() == set()


def test_readers_lose_a_restricted_schema_in_every_environment(control_db, polaris):
    _restrict(control_db, "gld_hr")
    assert restricted.enforced() == set()  # saved, but not in force before the sync
    assert restricted.sync() > 0
    for catalog in ("lakehouse", "lakehouse_dev", "lakehouse_test"):
        assert polaris.readable(catalog) == {"gld_markets"}
        assert (None, "NAMESPACE_LIST") in polaris.grants[catalog]  # names of schemas stay visible
    assert restricted.enforced() == {"gld_hr"}
    assert restricted.sync() == 0  # nothing left to do

    polaris.schemas.append("gld_new")  # not readable until the next sync
    assert "gld_new" not in polaris.readable()
    restricted.sync()
    assert polaris.readable() == {"gld_markets", "gld_new"}

    _restrict(control_db, "gld_hr", "gld_new")
    restricted.sync()
    assert polaris.readable() == {"gld_markets"}

    _restrict(control_db)
    restricted.sync(force=True)
    assert polaris.readable() is None and {ns for ns, _ in polaris.grants["lakehouse"]} == {None}


def test_a_failure_halfway_never_shows_more(control_db, polaris, monkeypatch):
    _restrict(control_db, "gld_hr")

    def broken(*a):
        raise RuntimeError("Polaris is down")

    monkeypatch.setattr(polaris, "grant_namespace_privilege", broken)
    with pytest.raises(RuntimeError):
        restricted.sync()
    assert polaris.readable() == set()


def test_only_admins_restrict_and_the_answer_says_if_it_is_in_force(client, polaris, control_db):  # noqa: F811
    url = "/api/catalog/restricted-schemas"
    for name, role in (("view", "viewer"), ("ana", "analyst"), ("eng", "engineer")):
        assert client.as_(name, role).put(f"{url}/gld_hr", json={}).status_code == 403
        assert client.delete(f"{url}/gld_hr").status_code == 403
    assert client.as_("ana", "analyst").get(url).status_code == 403
    root = client.as_("root", "admin")
    assert root.put(f"{url}/Not-a-schema", json={}).status_code == 422
    assert root.delete(f"{url}/gld_hr").status_code == 404
    r = root.put(f"{url}/gld_hr", json={"reason": "Salaries"})
    assert r.status_code == 200, r.text
    assert [(x["name"], x["reason"], x["created_by"], x["enforced"]) for x in r.json()] == [
        ("gld_hr", "Salaries", "root", True)
    ]
    assert client.as_("eng", "engineer").get(url).json()[0]["name"] == "gld_hr"
    with control_db.session_scope() as s:
        assert "catalog.schema.restrict" in {a.action for a in s.query(control_db.AuditEvent)}

    polaris.down = True
    root = client.as_("root", "admin")
    r = root.put(f"{url}/gld_markets", json={})
    assert r.status_code == 502 and "did not apply it yet" in r.json()["detail"]
    assert [(x["name"], x["enforced"]) for x in root.get(url).json()] == [("gld_hr", False), ("gld_markets", False)]
    polaris.down = False
    restricted.sync()  # what the scheduler does every minute
    assert all(x["enforced"] for x in root.get(url).json())
    assert root.delete(f"{url}/gld_markets").status_code == 200
    assert root.put(f"{url}/mdl_hr", json={}).status_code == 200  # where the SQL models of a project write
    assert root.delete(f"{url}/mdl_hr").status_code == 200
    assert polaris.readable() == {"gld_markets"}


def test_dashboards_do_not_pass_on_what_an_engineer_may_read(client, polaris, control_db, lake, monkeypatch):  # noqa: F811
    """The stored results of a chart are shared, so readers get their own while a schema is restricted."""
    from openlakehouse import dashboards as dash

    real = dash._execute

    def execute(sql, engine, access, values, user):
        if access == "read" and "gld_markets" in sql and restricted.names():
            raise duckdb.HTTPException("HTTP Error: GetTableInformation returned response code Forbidden_403")
        return real(sql, engine, access, values, user)

    monkeypatch.setattr(dash, "_execute", execute)
    eng = client.as_("eng", "engineer")
    d = _create(eng)
    kpi = d["widgets"][0]["id"]
    assert eng.post(f"/api/dashboards/{d['id']}/refresh", json={}).json()["results"][kpi]["rows"] == [[5]]
    assert client.as_("view", "viewer").get(f"/api/dashboards/{d['id']}/results").json()["results"][kpi]["rows"] == [
        [5]
    ]

    _restrict(control_db, "gld_markets")
    v = client.as_("view", "viewer")
    assert v.get(f"/api/dashboards/{d['id']}/results").json()["results"] == {}  # nor what was stored before
    eng = client.as_("eng", "engineer")
    assert eng.post(f"/api/dashboards/{d['id']}/refresh", json={}).json()["results"][kpi]["rows"] == [[5]]
    assert eng.get(f"/api/dashboards/{d['id']}").json()["last_refresh_error"] is None
    for name, role in (("view", "viewer"), ("ana", "analyst")):
        got = client.as_(name, role).get(f"/api/dashboards/{d['id']}/results").json()["results"][kpi]
        assert (got["status"], got["rows"]) == ("rejected", [])
        assert got["error"] == "gld_markets is restricted to engineers and admins. An admin can share it with you."
    ana = client.as_("ana", "analyst").post(f"/api/dashboards/{d['id']}/refresh", json={"force": True}).json()
    assert ana["results"][kpi]["rows"] == []
    eng = client.as_("eng", "engineer")  # and an analyst's refusal does not replace what engineers see
    assert eng.get(f"/api/dashboards/{d['id']}/results").json()["results"][kpi]["rows"] == [[5]]


def test_lists_skip_what_the_caller_may_not_see(control_db):
    from openlakehouse.semantic import tables_of
    from pyiceberg.exceptions import ForbiddenError

    class Cat:
        def list_namespaces(self):
            return [("gld_hr",)]

        def list_tables(self, ns):
            raise ForbiddenError("no")

    assert restricted.visible_tables(Cat(), "gld_hr") == tables_of(Cat()) == []
    _restrict(control_db, "gld_hr")
    assert (
        restricted.why_denied("SELECT 1 FROM lakehouse.GLD_HR.pay")
        == "gld_hr is restricted to engineers and admins. An admin can share it with you."
    )
    assert restricted.why_denied("SELECT 1 FROM lakehouse.gld_hr2.pay") is None
