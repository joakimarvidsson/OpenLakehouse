"""US climate (ADR-0207): Bronze to Gold on real lines of the source, 18 counties since 1895."""

from __future__ import annotations

import pytest


@pytest.fixture(scope="module")
def climate(users) -> dict:
    eng = users["engineer"]
    return eng.assert_succeeded(eng.ok("POST", "/pipelines/climate_medallion/runs", json={"params": {}})["id"])


def _ask(who, sql: str) -> list:
    return who.ok("POST", "/sql/execute", json={"sql": sql, "engine": "duckdb"})["rows"]


def test_the_warmest_year_and_a_heat_wave(users, climate):
    a = users["analyst"]
    assert _ask(a, "SELECT year, is_whole FROM lakehouse.gld_climate.fct_usa_year WHERE warmest_rank = 1") == [
        [2024, True]
    ]
    ((county, drought),) = _ask(
        a,
        "SELECT county, soil FROM lakehouse.gld_climate.fct_county_month "
        "WHERE county_code = '56021' AND month = DATE '2012-07-01'",
    )
    assert county == "Laramie, Wyoming" and "drought" in drought


def test_the_tables_say_what_they_hold(users, climate):
    table = str(users["analyst"].ok("GET", "/catalog/tables/gld_climate/fct_county_month"))
    assert "NOAA" in table and "degrees Celsius" in table and "mean of 1991 to 2020" in table


def test_the_ready_made_dashboard_shows_it(users, climate, suffix):
    eng = users["engineer"]
    board = eng.ok("POST", "/dashboard-templates/climate", json={"name": f"Climate {suffix}"})
    results = eng.ok("POST", f"/dashboards/{board['id']}/refresh", json={})["results"]
    assert {r["status"] for r in results.values()} == {"ok"}, results
    assert all(r["rows"] for r in results.values())
