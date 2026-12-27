"""New homes in the USA (ADR-0211): Bronze to Gold on real files of the source for four years and this year so far."""

from __future__ import annotations

import pytest


@pytest.fixture(scope="module")
def homes(users) -> dict:
    eng = users["engineer"]
    return eng.assert_succeeded(eng.ok("POST", "/pipelines/homes_medallion/runs", json={"params": {}})["id"])


def _ask(who, sql: str) -> list:
    return who.ok("POST", "/sql/execute", json={"sql": sql, "engine": "duckdb"})["rows"]


def test_new_homes_of_the_country_and_a_county(users, homes):
    a = users["analyst"]
    assert _ask(a, "SELECT homes, homes_change_pct FROM lakehouse.gld_homes.fct_usa_this_year") == [[1282057, -2.0]]
    assert _ask(
        a,
        "SELECT county, homes FROM lakehouse.gld_homes.fct_county_year WHERE year = 2025 ORDER BY homes DESC LIMIT 1",
    ) == [["Maricopa, Arizona", 31651]]


def test_the_tables_say_what_they_hold(users, homes):
    table = str(users["analyst"].ok("GET", "/catalog/tables/gld_homes/fct_county_this_year"))
    assert "Census Bureau" in table and "this year so far" in table and "Without the land" in table


def test_the_ready_made_dashboard_shows_it(users, homes, suffix):
    eng = users["engineer"]
    board = eng.ok("POST", "/dashboard-templates/us-homes", json={"name": f"Homes {suffix}"})
    results = eng.ok("POST", f"/dashboards/{board['id']}/refresh", json={})["results"]
    assert {r["status"] for r in results.values()} == {"ok"}, results
    assert all(r["rows"] for r in results.values())
