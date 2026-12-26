"""Per-user Polaris principals (ADR-0035) against a fake Polaris management API."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient


class FakePolaris:
    def __init__(self) -> None:
        self.principals: dict[str, set[str]] = {}
        self.calls: list[tuple] = []
        self.n = 0

    def _cred(self, name):
        from openlakehouse.lakehouse.polaris import ClientCredential

        self.n += 1
        return ClientCredential(f"id-{name}-{self.n}", f"secret-{self.n}")

    def ensure_principal(self, name):
        self.calls.append(("create", name))
        if name in self.principals:
            return None
        self.principals[name] = set()
        return self._cred(name)

    def rotate_principal(self, name):
        self.calls.append(("rotate", name))
        return self._cred(name)

    def assign_principal_role(self, name, role):
        self.calls.append(("assign", name, role))
        self.principals[name].add(role)

    def revoke_principal_role(self, name, role):
        self.calls.append(("revoke", name, role))
        self.principals[name].discard(role)

    def delete_principal(self, name):
        self.calls.append(("delete", name))
        self.principals.pop(name, None)


@pytest.fixture
def polaris(control_db, monkeypatch):
    from openlakehouse.lakehouse import principals

    fake = FakePolaris()
    monkeypatch.setattr(principals, "PolarisAdmin", lambda: fake)
    return fake


def P(id_="u1", role="analyst", name="ann"):
    from openlakehouse.security import Principal

    return Principal(id=id_, username=name, role=role)


def test_principal_created_once_with_role_scoped_sessions(polaris):
    from openlakehouse.db import CatalogPrincipal, session_scope
    from openlakehouse.lakehouse import principals

    a = principals.credential_for(P(), "read")
    assert a.principal == "olh_u_u1" and a.scope == "PRINCIPAL_ROLE:olh_readers"
    assert polaris.principals == {"olh_u_u1": {"olh_readers"}}
    again = principals.credential_for(P(), "read")
    assert again.credential == a.credential
    assert [c[0] for c in polaris.calls].count("create") == 1
    with session_scope() as db:
        row = db.get(CatalogPrincipal, "u1")
        assert row.roles == "olh_readers" and a.credential.client_secret not in row.secret_encrypted

    with pytest.raises(PermissionError):
        principals.credential_for(P(), "write")

    # promoted to engineer: writer membership is added on next use, sessions still ask for one role only
    w = principals.credential_for(P(role="engineer"), "write")
    assert w.scope == "PRINCIPAL_ROLE:olh_writers"
    assert principals.credential_for(P(role="engineer"), "read").scope == "PRINCIPAL_ROLE:olh_readers"
    assert polaris.principals["olh_u_u1"] == {"olh_readers", "olh_writers"}


def test_existing_principal_without_secret_is_rotated(polaris):
    from openlakehouse.lakehouse import principals

    polaris.principals["olh_u_u2"] = set()
    c = principals.credential_for(P("u2"), "read")
    assert ("rotate", "olh_u_u2") in polaris.calls and c.credential.client_id.startswith("id-olh_u_u2")


def test_role_downgrade_revokes_and_disable_deletes(polaris):
    from openlakehouse.lakehouse import principals

    forgotten = []
    principals.on_forget(forgotten.append)
    try:
        principals.credential_for(P(role="engineer"), "write")
        principals.sync_role("u1", "viewer")
        assert polaris.principals["olh_u_u1"] == {"olh_readers"} and forgotten == ["u1"]
        principals.sync_role("u1", "viewer")  # nothing more to revoke
        assert [c for c in polaris.calls if c[0] == "revoke"] == [("revoke", "olh_u_u1", "olh_writers")]
        assert principals.drop("u1") and "olh_u_u1" not in polaris.principals
        assert not principals.drop("u1")
        # re-enabled later: a fresh principal
        principals.credential_for(P(), "read")
        assert "olh_u_u1" in polaris.principals
    finally:
        principals._forget_hooks.remove(forgotten.append)


def test_admin_changes_reach_polaris(polaris):
    from openlakehouse.db import AuditEvent, User, session_scope
    from openlakehouse.lakehouse import principals
    from openlakehouse.main import create_app
    from openlakehouse.security import hash_password, issue_token

    with session_scope() as db:
        admin = User(username="root", display_name="", role="admin", password_hash=hash_password("x" * 12))
        eng = User(username="eng", display_name="", role="engineer", password_hash=hash_password("x" * 12))
        db.add_all([admin, eng])
        db.commit()
        token, eng_id = issue_token(admin)[0], eng.id
    principals.credential_for(P(eng_id, "engineer", "eng"), "write")
    client = TestClient(create_app(run_startup=False))
    h = {"Authorization": f"Bearer {token}"}
    assert client.patch(f"/api/users/{eng_id}", json={"role": "analyst"}, headers=h).status_code == 200
    assert polaris.principals[f"olh_u_{eng_id}"] == {"olh_readers"}
    assert client.patch(f"/api/users/{eng_id}", json={"disabled": True}, headers=h).status_code == 200
    assert f"olh_u_{eng_id}" not in polaris.principals
    with session_scope() as db:
        actions = [e.action for e in db.query(AuditEvent)]
    assert "catalog.principal.delete" in actions


def test_polaris_failure_is_audited_not_raised(polaris, monkeypatch):
    from openlakehouse.db import AuditEvent, session_scope
    from openlakehouse.lakehouse import principals

    principals.credential_for(P(role="engineer"), "write")

    def boom(*a):
        raise RuntimeError("polaris down")

    monkeypatch.setattr(polaris, "revoke_principal_role", boom)
    principals.access_changed("u1", "ann", "viewer")
    with session_scope() as db:
        ev = db.query(AuditEvent).filter(AuditEvent.action == "catalog.principal.sync").one()
    assert ev.outcome == "failed" and "polaris down" in ev.detail


def test_principal_catalog_uses_own_credential(polaris, monkeypatch):
    from openlakehouse.config import get_settings
    from openlakehouse.lakehouse import catalog

    monkeypatch.setenv("OLH_CATALOG_USER_PRINCIPALS", "true")
    get_settings.cache_clear()
    seen = []
    monkeypatch.setattr(catalog, "load_catalog", lambda name, **props: seen.append((name, props)) or object())
    catalog.reset_catalog_cache()
    try:
        c1 = catalog.principal_catalog(P(), "dev")
        assert catalog.principal_catalog(P(), "dev") is c1  # cached per (user, access, env)
        name, props = seen[0]
        assert props["scope"] == "PRINCIPAL_ROLE:olh_readers" and props["credential"].startswith("id-olh_u_u1")
        assert props["warehouse"].endswith("_dev")
        catalog.principal_catalog(P("u9", "engineer", "eve"), "prod")
        assert seen[-1][1]["scope"] == "PRINCIPAL_ROLE:olh_writers"
        catalog.principal_catalog(P("u9", "engineer", "eve"), "prod", "read")
        assert seen[-1][1]["scope"] == "PRINCIPAL_ROLE:olh_readers"
        catalog.forget_owner("u1")
        catalog.principal_catalog(P(), "dev")
        assert len(seen) == 4
    finally:
        catalog.reset_catalog_cache()
        get_settings.cache_clear()


def test_switched_off_uses_service_principals(control_db, monkeypatch):
    from openlakehouse.lakehouse import catalog

    monkeypatch.setattr(catalog, "get_catalog", lambda access, environment="prod": (access, environment))
    assert catalog.principal_catalog(P(role="engineer"), "test") == ("write", "test")
    assert catalog.principal_catalog(P(), "prod") == ("read", "prod")


def test_query_engines_per_caller(polaris, monkeypatch):
    from openlakehouse.config import get_settings
    from openlakehouse.lakehouse import query

    monkeypatch.setenv("OLH_CATALOG_USER_PRINCIPALS", "true")
    get_settings.cache_clear()
    monkeypatch.setattr(query._Engine, "open", lambda self: None)
    svc = query.QueryService()
    svc.MAX_USER_ENGINES = 2
    try:
        e1 = svc._for("read", "prod", P())
        assert e1.scope == "PRINCIPAL_ROLE:olh_readers" and e1.credential.startswith("id-olh_u_u1")
        assert svc._for("read", "prod", P()) is e1
        svc._for("read", "prod", P("u2", name="bob"))
        svc._for("read", "prod", P("u3", name="cy"))
        assert ("u1", "read", "prod") not in svc._user_engines and len(svc._user_engines) == 2
        svc.forget_owner("u2")
        assert [k[0] for k in svc._user_engines] == ["u3"]
        monkeypatch.setattr(svc, "_engine", lambda access, environment="prod": ("svc", access))
        assert svc._for("read", "prod", None) == ("svc", "read")
    finally:
        get_settings.cache_clear()


def test_admin_lists_principals_without_secrets(polaris):
    from openlakehouse.db import User, session_scope
    from openlakehouse.lakehouse import principals
    from openlakehouse.main import create_app
    from openlakehouse.security import hash_password, issue_token

    principals.credential_for(P(role="engineer"), "write")
    with session_scope() as db:
        tokens = {}
        for role in ("admin", "engineer"):
            u = User(username=role, display_name="", role=role, password_hash=hash_password("x" * 12))
            db.add(u)
            db.flush()
            tokens[role] = issue_token(u)[0]
        db.commit()
    client = TestClient(create_app(run_startup=False))
    assert (
        client.get("/api/catalog/principals", headers={"Authorization": f"Bearer {tokens['engineer']}"}).status_code
        == 403
    )
    r = client.get("/api/catalog/principals", headers={"Authorization": f"Bearer {tokens['admin']}"})
    assert r.status_code == 200
    (row,) = r.json()
    assert row["principal"] == "olh_u_u1" and row["principal_roles"] == ["olh_readers", "olh_writers"]
    assert "secret" not in r.text


def test_a_table_that_was_just_made_is_found(monkeypatch):
    """DuckDB remembers that a schema is not there. Somebody opens a dashboard, loads its data, and opens it again."""
    import duckdb
    from openlakehouse.lakehouse import query

    schemas, opened = [], []

    def open_engine(self):
        self.con = duckdb.connect()
        self.con.execute("ATTACH ':memory:' AS lakehouse")
        for name in schemas:
            self.con.execute(f"CREATE SCHEMA lakehouse.{name}")
            self.con.execute(f"CREATE TABLE lakehouse.{name}.t AS SELECT 7 AS n")
        opened.append(self)

    monkeypatch.setattr(query._Engine, "open", open_engine)
    svc = query.QueryService()
    ask = "SELECT n FROM lakehouse.gld_new.t"
    uses = (
        lambda: svc.execute(ask, "read", 10).rows,
        lambda: svc.use(lambda cur: cur.execute(ask).fetchall(), "read"),
        lambda: svc.export_arrow(ask, "read", 10).to_pylist(),
    )
    for use, want in zip(uses, ([[7]], [(7,)], [{"n": 7}]), strict=True):
        schemas.clear()
        svc.reset()
        for _ in range(3):
            with pytest.raises(duckdb.CatalogException, match="does not exist"):
                use()  # the engine is new, so a wrong name does not open another one
        before = len(opened)
        schemas.append("gld_new")
        opened[-1].created -= svc.FRESH_S
        assert use() == want and len(opened) == before + 1
        assert use() == want and len(opened) == before + 1
