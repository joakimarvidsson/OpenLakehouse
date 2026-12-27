"""What medicines cost US pharmacies (ADR-0228): Bronze to Gold on real rows of the source."""

from __future__ import annotations

import pytest


@pytest.fixture(scope="module")
def medicines(users) -> dict:
    eng = users["engineer"]
    return eng.assert_succeeded(eng.ok("POST", "/pipelines/medicines_medallion/runs", json={"params": {}})["id"])


def test_a_brand_costs_many_times_its_generic(users, medicines):
    sql = (
        "SELECT kind, times_generic_price > 100 AS much, is_current FROM lakehouse.gld_medicines.dim_medicine "
        "WHERE name = 'Lipitor'"
    )
    for engine in ("duckdb", "trino"):
        rows = users["analyst"].ok("POST", "/sql/execute", json={"sql": sql, "engine": engine})["rows"]
        assert rows == [["Brand", True, True]]


def test_the_newest_month_is_that_of_the_dimension(users, medicines):
    sql = (
        "SELECT count(*) FROM lakehouse.gld_medicines.dim_medicine d JOIN lakehouse.gld_medicines.fct_medicine_month f "
        "ON f.medicine = d.medicine AND f.month = d.last_month AND f.price_usd = d.price_usd "
        "HAVING count(*) = (SELECT count(*) FROM lakehouse.gld_medicines.dim_medicine)"
    )
    assert users["analyst"].ok("POST", "/sql/execute", json={"sql": sql, "engine": "duckdb"})["rows"]


def test_the_ready_made_dashboard_shows_it(users, medicines, suffix):
    eng = users["engineer"]
    board = eng.ok("POST", "/dashboard-templates/medicine-prices", json={"name": f"Medicines {suffix}"})
    results = eng.ok("POST", f"/dashboards/{board['id']}/refresh", json={})["results"]
    assert {r["status"] for r in results.values()} == {"ok"}, results
    assert all(r["rows"] for r in results.values())
