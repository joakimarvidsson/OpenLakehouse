"""War and organized violence (ADR-0215): Bronze to Gold on real rows of the source."""

from __future__ import annotations

import pytest


@pytest.fixture(scope="module")
def conflicts(users) -> dict:
    eng = users["engineer"]
    return eng.assert_succeeded(eng.ok("POST", "/pipelines/conflicts_medallion/runs", json={"params": {}})["id"])


def test_totals_are_those_of_the_events(users, conflicts):
    sql = (
        "SELECT (SELECT sum(deaths) FROM lakehouse.gld_conflicts.fct_event) = "
        "(SELECT sum(deaths) FROM lakehouse.gld_conflicts.fct_country_year), "
        "(SELECT count(DISTINCT is_preliminary) FROM lakehouse.gld_conflicts.fct_event)"
    )
    rows = users["analyst"].ok("POST", "/sql/execute", json={"sql": sql, "engine": "duckdb"})["rows"]
    assert rows == [[True, 2]]


def test_the_tables_name_the_source(users, conflicts):
    for table in ("fct_event", "fct_country_year", "dim_parties"):
        text = str(users["analyst"].ok("GET", f"/catalog/tables/gld_conflicts/{table}"))
        assert "Uppsala" in text and "CC BY 4.0" in text and "10.1093/jopres/xjag046" in text


def test_the_ready_made_dashboard_shows_it(users, conflicts, suffix):
    eng = users["engineer"]
    board = eng.ok("POST", "/dashboard-templates/conflicts", json={"name": f"Conflicts {suffix}"})
    results = eng.ok("POST", f"/dashboards/{board['id']}/refresh", json={})["results"]
    assert {r["status"] for r in results.values()} == {"ok"}, results
    assert all(r["rows"] for r in results.values())
