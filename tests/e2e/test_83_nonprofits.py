"""US nonprofits (ADR-0212): Bronze to Gold on real rows of the source."""

from __future__ import annotations

import pytest


@pytest.fixture(scope="module")
def nonprofits(users) -> dict:
    eng = users["engineer"]
    return eng.assert_succeeded(eng.ok("POST", "/pipelines/nonprofits_medallion/runs", json={"params": {}})["id"])


def test_the_largest_nonprofit(users, nonprofits):
    sql = (
        "SELECT o.name, a.field FROM lakehouse.gld_nonprofits.dim_organization o "
        "JOIN lakehouse.gld_nonprofits.dim_activity a USING (activity_code) "
        "ORDER BY o.revenue_usd DESC NULLS LAST LIMIT 1"
    )
    rows = users["analyst"].ok("POST", "/sql/execute", json={"sql": sql, "engine": "duckdb"})["rows"]
    assert rows == [["KAISER FOUNDATION HEALTH PLAN INC", "Health Care"]]


def test_the_tables_say_what_they_hold(users, nonprofits):
    table = str(users["analyst"].ok("GET", "/catalog/tables/gld_nonprofits/dim_organization"))
    assert "Internal Revenue Service" in table and "Not the same for all" in table and "street" not in table


def test_the_ready_made_dashboard_shows_it(users, nonprofits, suffix):
    eng = users["engineer"]
    board = eng.ok("POST", "/dashboard-templates/us-nonprofits", json={"name": f"Nonprofits {suffix}"})
    results = eng.ok("POST", f"/dashboards/{board['id']}/refresh", json={})["results"]
    assert {r["status"] for r in results.values()} == {"ok"}, results
    assert all(r["rows"] for r in results.values())
