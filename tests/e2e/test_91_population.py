"""Population of the world to 2100 (ADR-0240): Bronze to Gold on a recorded part of the UN's files."""

from __future__ import annotations

import pytest


@pytest.fixture(scope="module")
def population(users) -> dict:
    eng = users["engineer"]
    return eng.assert_succeeded(eng.ok("POST", "/pipelines/population_medallion/runs", json={"params": {}})["id"])


def _ask(who, sql: str) -> list:
    return who.ok("POST", "/sql/execute", json={"sql": sql, "engine": "duckdb"})["rows"]


def test_people_now_and_in_the_forecast(users, population):
    rows = _ask(
        users["analyst"],
        "SELECT population, population_low_95 < population AND population < population_high_95 "
        "FROM lakehouse.gld_population.fct_area_year y JOIN lakehouse.gld_population.dim_area a USING (area_code) "
        "WHERE a.country_code = 'NGA' AND a.region = 'Africa' AND y.year = 2050",
    )
    assert rows == [[359185556, True]]


def test_the_files_are_read_once(users, population):
    eng = users["engineer"]
    again = eng.assert_succeeded(eng.ok("POST", "/pipelines/population_medallion/runs", json={"params": {}})["id"])
    ingest = next(s for s in again["steps"] if s["name"] == "ingest")
    assert ingest["rows_out"] == 0


def test_the_ready_made_dashboard_shows_it(users, population, suffix):
    eng = users["engineer"]
    board = eng.ok("POST", "/dashboard-templates/population", json={"name": f"Population {suffix}"})
    results = eng.ok("POST", f"/dashboards/{board['id']}/refresh", json={})["results"]
    assert {r["status"] for r in results.values()} == {"ok"}, results
    assert all(r["rows"] for r in results.values())
