"""Change the columns of a table in the real catalog, read it with SQL, and go back (ADR-0094)."""

from __future__ import annotations

import pytest


@pytest.fixture(scope="module")
def table(users, suffix):
    eng, ns = users["engineer"], f"sbx_cols_{suffix}"
    eng.ok("POST", "/catalog/namespaces", json={"name": ns})
    _sql(eng, f"CREATE TABLE lakehouse.{ns}.t AS SELECT 1::INTEGER AS id, 'a' AS note, 2.5::DOUBLE AS price")
    yield ns
    _sql(eng, f"DROP TABLE IF EXISTS lakehouse.{ns}.t")
    _sql(eng, f"DROP SCHEMA IF EXISTS lakehouse.{ns}")


def _sql(api, sql):
    return api.ok("POST", "/sql/execute", json={"sql": sql})


def test_change_columns_read_and_go_back(users, table):
    eng, url = users["engineer"], f"/catalog/tables/{table}/t/columns"
    select = f"SELECT * FROM lakehouse.{table}.t ORDER BY id"
    now = users["viewer"].ok("GET", url)["schema_id"]
    changes = [
        {"op": "drop", "name": "note"},
        {"op": "rename", "name": "price", "to": "price_usd"},
        {"op": "widen", "name": "id", "type": "long"},
        {"op": "add", "name": "volume", "type": "decimal(18,2)"},
    ]
    body = {"changes": changes, "schema_id": now}
    assert users["analyst"].post(url, json=body).status_code == 403
    assert eng.ok("POST", f"{url}/check", json=body)["used_by"] == []
    eng.ok("POST", url, json=body)
    out = _sql(eng, select)
    assert [c["name"] for c in out["columns"]] == ["id", "price_usd", "volume"]
    assert eng.post(url, json=body).status_code == 409  # based on the columns from before

    # Nothing was written since, so everything comes back, also the values of the dropped column.
    seen = eng.ok("GET", url)
    before = next(e for e in seen["earlier"] if e["schema_id"] == now)
    assert before["blocked"] is None and "brings back note" in before["going_back"]
    eng.ok("POST", f"{url}/restore", json={"schema_id": seen["schema_id"], "to_schema_id": now})
    out = _sql(eng, select)
    assert [c["name"] for c in out["columns"]] == ["id", "note", "price"] and out["rows"] == [[1, "a", 2.5]]


def test_no_way_back_after_wider_values(users, table):
    eng, url = users["engineer"], f"/catalog/tables/{table}/t/columns"
    now = eng.ok("GET", url)["schema_id"]
    eng.ok("POST", url, json={"changes": [{"op": "widen", "name": "id", "type": "long"}], "schema_id": now})
    _sql(eng, f"INSERT INTO lakehouse.{table}.t (id, note, price) VALUES (5000000000, 'b', 1.0)")
    seen = eng.ok("GET", url)
    assert "do not fit in int" in next(e for e in seen["earlier"] if e["schema_id"] == now)["blocked"]
    r = eng.post(f"{url}/restore", json={"schema_id": seen["schema_id"], "to_schema_id": now})
    assert r.status_code == 422
    assert len(_sql(eng, f"SELECT id FROM lakehouse.{table}.t")["rows"]) == 2
