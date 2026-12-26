"""Restricted schemas (ADR-0086): viewers and analysts cannot read them, however they try."""

from __future__ import annotations

import os

import httpx
import pytest

from .conftest import Api
from .test_02_security import _catalog_headers, reader_principal

NS = "gld_e2e_private"
OPEN = "lakehouse.gld_markets.dim_symbol"


def _sql(api: Api, sql: str, engine: str = "duckdb") -> httpx.Response:
    return api.post("/sql/execute", json={"sql": sql, "engine": engine})


def _table(eng: Api, name: str, columns: str, values: str) -> None:
    """DuckDB cannot run CREATE TABLE AS on Iceberg while its access to local files is switched off."""
    _sql(eng, f"DROP TABLE IF EXISTS {name}")
    for sql in (f"CREATE TABLE {name} ({columns})", f"INSERT INTO {name} VALUES {values}"):
        r = _sql(eng, sql)
        assert r.status_code == 200, r.text


@pytest.fixture(scope="module")
def secret(users):
    eng, admin = users["engineer"], users["admin"]
    assert eng.post("/catalog/namespaces", json={"name": NS}).status_code in (201, 409)
    _table(eng, f"lakehouse.{NS}.pay", "who VARCHAR, pay INTEGER", "('ann', 4242)")
    assert _sql(users["analyst"], f"SELECT pay FROM lakehouse.{NS}.pay").json()["rows"] == [[4242]]
    got = admin.ok("PUT", f"/catalog/restricted-schemas/{NS}", json={"reason": "e2e"})
    assert [r["enforced"] for r in got if r["name"] == NS] == [True]
    yield f"lakehouse.{NS}.pay"
    admin.delete(f"/catalog/restricted-schemas/{NS}")
    _sql(eng, f"DROP TABLE IF EXISTS lakehouse.{NS}.pay")


def test_analysts_cannot_read_it_in_any_way(users, secret):
    a = users["analyst"]
    r = _sql(a, f"SELECT * FROM {secret}")
    assert r.status_code == 403 and "restricted to engineers and admins" in r.json()["detail"]
    for sql in (
        f"SELECT * FROM query_table('{secret}')",
        f"SELECT * FROM iceberg_snapshots({secret})",
        f"DESCRIBE {secret}",
        f"SELECT (SELECT max(pay) FROM {secret}) AS p FROM {OPEN}",
    ):
        r = _sql(a, sql)
        assert r.status_code >= 400 and "4242" not in r.text, sql
    for path in (f"/catalog/tables/{NS}/pay", f"/catalog/tables/{NS}/pay/preview", f"/catalog/namespaces/{NS}/tables"):
        assert a.get(path).status_code == 403, path
    assert a.post("/sql/export", json={"sql": f"SELECT * FROM {secret}", "format": "csv"}).status_code >= 400
    if os.environ.get("OLH_E2E_PROFILE") == "full":
        assert _sql(a, f"SELECT * FROM {secret}", "trino").status_code >= 400
        assert _sql(a, f"SELECT count(*) FROM {OPEN}", "trino").status_code == 200


def test_the_rest_still_works_for_readers(users, secret):
    a, v = users["analyst"], users["viewer"]
    assert _sql(a, f"SELECT count(*) FROM {OPEN}").status_code == 200
    assert _sql(a, "SELECT table_name FROM information_schema.tables").status_code == 200
    listed = {n["name"]: n["restricted"] for n in v.ok("GET", "/catalog/namespaces")}
    assert listed[NS] is True and listed["gld_markets"] is False
    assert "pay" not in {t["table"] for t in a.ok("GET", "/sql/schema")["tables"] if t["namespace"] == NS}
    v.ok("GET", "/overview")
    assert not [h for h in v.ok("GET", "/catalog/search", params={"q": "pay"}) if h["namespace"] == NS]


def test_the_catalog_itself_refuses_readers(secret):
    with reader_principal() as (cid, key):
        h, base = _catalog_headers(cid, key)
        assert httpx.get(f"{base}/namespaces/{NS}/tables/pay", headers=h).status_code == 403
        assert httpx.get(f"{base}/namespaces/gld_markets/tables/dim_symbol", headers=h).status_code == 200


def test_engineers_read_it_and_new_schemas_are_open(users, secret):
    eng = users["engineer"]
    assert _sql(eng, f"SELECT pay FROM {secret}").json()["rows"] == [[4242]]
    name = "sbx_e2e_open"
    assert eng.post("/catalog/namespaces", json={"name": name}).status_code in (201, 409)
    _table(eng, f"lakehouse.{name}.t", "n INTEGER", "(7)")
    assert _sql(users["analyst"], f"SELECT n FROM lakehouse.{name}.t").json()["rows"] == [[7]]
    _sql(eng, f"DROP TABLE lakehouse.{name}.t")


def test_it_can_be_shared_with_one_person(users, secret):
    """ADR-0110: Polaris lets that person read it, and nobody else."""
    admin, a, v = users["admin"], users["analyst"], users["viewer"]
    name = a.ok("GET", "/auth/me")["username"]
    path = f"/catalog/restricted-schemas/{NS}/people/{name}"
    try:
        got = admin.ok("PUT", path)
        assert [(r["people"], r["enforced"]) for r in got if r["name"] == NS] == [([name], True)]
        assert _sql(a, f"SELECT pay FROM {secret}").json()["rows"] == [[4242]]
        assert a.ok("GET", f"/catalog/tables/{NS}/pay/preview")["rows"]
        assert [t["name"] for t in a.ok("GET", f"/catalog/namespaces/{NS}/tables")] == ["pay"]
        assert _sql(a, f"SELECT count(*) FROM {OPEN}").status_code == 200
        assert _sql(a, f"INSERT INTO {secret} VALUES ('eve', 1)").status_code >= 400
        assert v.get(f"/catalog/tables/{NS}/pay/preview").status_code == 403
        with reader_principal() as (cid, key):
            h, base = _catalog_headers(cid, key)
            assert httpx.get(f"{base}/namespaces/{NS}/tables/pay", headers=h).status_code == 403
    finally:
        admin.delete(path)
    assert _sql(a, f"SELECT pay FROM {secret}").status_code == 403
    assert a.get(f"/catalog/namespaces/{NS}/tables").status_code == 403


def test_lifting_it_shows_the_tables_again(users, secret):
    users["admin"].ok("DELETE", f"/catalog/restricted-schemas/{NS}")
    assert _sql(users["analyst"], f"SELECT pay FROM {secret}").json()["rows"] == [[4242]]
