"""Connections registry: config validation, secret handling and redaction (no services needed)."""

import socket

import pytest
from fastapi.testclient import TestClient
from openlakehouse import connections as c
from openlakehouse.connections import ConnectionConfigError, ResolvedConnection, redact, validate_config

SECRET = "pa$$:w0rd/@?&=secret"  # noqa: S105 — synthetic test value


def _closed_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def test_validate_sql_config():
    cfg = validate_config("postgres", {"host": "db.internal", "database": "app", "username": "reader"})
    assert cfg == {"host": "db.internal", "database": "app", "username": "reader"}
    for bad in (
        {"host": "db", "database": "app"},  # username missing
        {"host": "db", "database": "app", "username": "u", "password": "x"},  # secrets never in config
        {"host": "db;rm -rf", "database": "app", "username": "u"},
        {"host": "db", "database": "app", "username": "u", "port": 70000},
    ):
        with pytest.raises(ConnectionConfigError):
            validate_config("postgres", bad)


@pytest.mark.parametrize(
    "cfg",
    [
        {"base_url": "https://user:pw@api.example.com"},
        {"base_url": "ftp://api.example.com"},
        {"base_url": "https://api.example.com", "headers": {"Authorization": "Bearer x"}},
        {"base_url": "https://api.example.com", "headers": {"X-Api-Key": "x"}},
        {"base_url": "https://api.example.com", "auth": {"type": "api_key"}},
        {"base_url": "https://api.example.com", "auth": {"type": "basic"}},
    ],
)
def test_http_config_rejects_credentials_outside_the_secret(cfg):
    with pytest.raises(ConnectionConfigError):
        validate_config("http", cfg)


def test_secret_required_rules():
    assert c.secret_required("postgres", {}) and c.secret_required("s3", {})
    assert not c.secret_required("http", {"auth": {"type": "none"}})
    assert c.secret_required("http", {"auth": {"type": "bearer"}})


def test_redact_removes_secret_in_all_encodings():
    from urllib.parse import quote, quote_plus

    msg = f"failed {SECRET} url=https://h/x?key={quote(SECRET, safe='')}&k2={quote_plus(SECRET)} db=postgresql://u:{SECRET}@h/db"
    out = redact(msg, [SECRET])
    assert "w0rd" not in out and "postgresql://u:***@h/db" in out
    assert redact("postgresql://bob:hunter22@db:5432/x") == "postgresql://bob:***@db:5432/x"


def test_resolved_connection_repr_hides_secret():
    conn = ResolvedConnection("x", "postgres", {"host": "h", "database": "d", "username": "u"}, SECRET)
    assert SECRET not in repr(conn)
    url = conn.sqlalchemy_url()
    assert SECRET not in str(url) and SECRET not in repr(url)
    assert conn.public_uri("public.orders") == "postgres://h:5432/d/public.orders"


@pytest.mark.parametrize("kind", ["postgres", "mysql"])
def test_failing_sql_connection_test_does_not_leak_password(kind):
    conn = ResolvedConnection(
        "x", kind, {"host": "127.0.0.1", "port": _closed_port(), "database": "d", "username": "u"}, SECRET
    )
    res = c.test_connection(conn)
    assert res["ok"] is False and res["message"]
    assert "w0rd" not in res["message"] and SECRET not in res["message"]


def test_failing_http_connection_test_does_not_leak_api_key():
    conn = ResolvedConnection(
        "x",
        "http",
        validate_config(
            "http",
            {
                "base_url": f"http://127.0.0.1:{_closed_port()}",
                "auth": {"type": "api_key", "name": "key", "location": "query"},
            },
        ),
        SECRET,
    )
    res = c.test_connection(conn)
    assert res["ok"] is False and "w0rd" not in res["message"]


def test_http_auth_mapping():
    base = {"base_url": "https://h"}
    bearer = ResolvedConnection("x", "http", {**base, "auth": {"type": "bearer"}}, "tok")
    assert bearer.http_auth() == ({"Authorization": "Bearer tok"}, {}, None)
    q = ResolvedConnection("x", "http", {**base, "auth": {"type": "api_key", "name": "k", "location": "query"}}, "s")
    assert q.http_auth() == ({}, {"k": "s"}, None)
    basic = ResolvedConnection("x", "http", {**base, "auth": {"type": "basic", "username": "u"}}, "p")
    assert basic.http_auth() == ({}, {}, ("u", "p"))


# ------------------------------------------------------------------------------ API (SQLite-backed)
@pytest.fixture
def client(tmp_path, monkeypatch):
    from openlakehouse import config, db
    from openlakehouse.main import create_app
    from openlakehouse.security import Principal, current_principal
    from pyarrow import fs

    monkeypatch.setenv("OLH_DATABASE_URL", f"sqlite:///{tmp_path}/cp.db")
    monkeypatch.setenv("OLH_LANDING_MAX_BYTES", "1000")
    for f in (config.get_settings, db.get_engine, db._session_factory):
        f.cache_clear()
    db.Base.metadata.create_all(db.get_engine())
    (tmp_path / "s3" / "lakehouse" / "landing" / "sales").mkdir(parents=True)  # S3 needs no directories
    local = fs.SubTreeFileSystem(str(tmp_path / "s3"), fs.LocalFileSystem())
    monkeypatch.setattr("openlakehouse.routers.files.platform_s3", lambda: local)
    audits: list[tuple] = []
    monkeypatch.setattr("openlakehouse.routers.connections.audit", lambda *a, **k: audits.append(a))
    app = create_app(run_startup=False)
    who = {"p": Principal("1", "eng", "engineer")}
    app.dependency_overrides[current_principal] = lambda: who["p"]
    tc = TestClient(app)
    tc.who = who
    tc.root = tmp_path / "s3"
    tc.audits = audits
    yield tc
    for f in (config.get_settings, db.get_engine, db._session_factory):
        f.cache_clear()


def _pg(name="src", **kw):
    return {
        "name": name,
        "kind": "postgres",
        "config": {"host": "127.0.0.1", "port": _closed_port(), "database": "d", "username": "reader"},
        "secret": SECRET,
        **kw,
    }


def test_api_never_returns_or_stores_plaintext_secret(client):
    from openlakehouse import db
    from sqlalchemy import select

    r = client.post("/api/connections", json=_pg())
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["has_secret"] is True and "secret" not in body and SECRET not in r.text
    assert SECRET not in client.get("/api/connections").text
    assert SECRET not in client.get(f"/api/connections/{body['id']}").text
    with db.session_scope() as s:
        row = s.scalar(select(db.Connection))
        assert SECRET not in row.secret_encrypted and SECRET not in str(row.config)

    t = client.post(f"/api/connections/{body['id']}/test")
    assert t.status_code == 200 and t.json()["ok"] is False and "w0rd" not in t.text

    assert client.post("/api/connections", json=_pg()).status_code == 409
    assert client.post("/api/connections", json={**_pg("nosecret"), "secret": None}).status_code == 422
    assert client.post("/api/connections", json={**_pg("Bad Name")}).status_code == 422

    p = client.patch(f"/api/connections/{body['id']}", json={"secret": "new-secret-value", "description": "d"})
    assert p.status_code == 200 and "new-secret-value" not in p.text and p.json()["has_secret"]
    assert client.patch(f"/api/connections/{body['id']}", json={"clear_secret": True}).status_code == 422
    assert client.delete(f"/api/connections/{body['id']}").status_code == 204
    assert client.get(f"/api/connections/{body['id']}").status_code == 404
    audit = repr(client.audits)
    for action in ("connection.create", "connection.test", "connection.update", "connection.delete"):
        assert action in audit
    assert SECRET not in audit and "w0rd" not in audit and "new-secret-value" not in audit


def test_viewer_cannot_create_or_test(client):
    from openlakehouse.security import Principal

    cid = client.post("/api/connections", json=_pg()).json()["id"]
    client.who["p"] = Principal("2", "v", "viewer")
    assert client.post("/api/connections", json=_pg("other")).status_code == 403
    assert client.post(f"/api/connections/{cid}/test").status_code == 403
    assert client.patch(f"/api/connections/{cid}", json={"description": "x"}).status_code == 403
    assert client.delete(f"/api/connections/{cid}").status_code == 403
    assert client.get("/api/connections").status_code == 200


def test_landing_upload_sanitises_and_limits(client):
    r = client.post(
        "/api/files/landing", files={"file": ("../../etc/My File.csv", b"a,b\n1,2\n")}, data={"folder": "sales"}
    )
    assert r.status_code == 201, r.text
    assert r.json() == {"path": "landing/sales/My_File.csv", "size": 8}
    assert (client.root / "lakehouse" / "landing" / "sales" / "My_File.csv").read_bytes() == b"a,b\n1,2\n"
    assert client.post("/api/files/landing", files={"file": ("x.exe", b"MZ")}).status_code == 422
    assert (
        client.post("/api/files/landing", files={"file": ("x.csv", b"a")}, data={"folder": "../x"}).status_code == 422
    )
    big = client.post("/api/files/landing", files={"file": ("big.csv", b"x" * 1001)})
    assert big.status_code == 413 and not (client.root / "lakehouse" / "landing" / "big.csv").exists()
    listing = client.get("/api/files/landing").json()
    assert [f["path"] for f in listing] == ["landing/sales/My_File.csv"]


def test_names_hosts_and_headers_reject_a_trailing_newline(client):
    """``re.match`` with ``$`` accepts ``"name\\n"``; validation must match the whole string."""
    assert client.post("/api/connections", json=_pg("src\n")).status_code == 422
    assert client.post("/api/connections", json=_pg("src")).status_code == 201
    bad_host = {"host": "db.internal\n", "database": "app", "username": "reader"}
    with pytest.raises(ConnectionConfigError):
        validate_config("postgres", bad_host)
    with pytest.raises(ConnectionConfigError):
        validate_config("http", {"base_url": "https://api.example.com", "headers": {"X-Trace\n": "1"}})
