"""How Americans live (ADR-0232): Bronze to Gold on real rows of the source."""

from __future__ import annotations

import pytest


@pytest.fixture(scope="module")
def households(users) -> dict:
    eng = users["engineer"]
    return eng.assert_succeeded(eng.ok("POST", "/pipelines/households_medallion/runs", json={"params": {}})["id"])


def _ask(who, sql: str) -> list:
    return who.ok("POST", "/sql/execute", json={"sql": sql, "engine": "duckdb"})["rows"]


def test_rent_and_income_of_the_country(users, households):
    sql = "SELECT year, rent_usd, household_income_usd FROM lakehouse.gld_households.fct_usa_year ORDER BY 1"
    assert _ask(users["analyst"], sql) == [[2024, 1487, 81604], [2025, 1557, 84780]]


def test_people_of_all_counties_are_the_people_of_all_states(users, households):
    sql = (
        "SELECT count(*), count(DISTINCT state_code), sum(population)::BIGINT "
        "FROM lakehouse.gld_households.fct_county_year"
    )
    assert _ask(users["analyst"], sql) == [[3144, 51, 334922499]]


def test_a_second_run_loads_nothing(users, households):
    eng = users["engineer"]
    again = eng.assert_succeeded(eng.ok("POST", "/pipelines/households_medallion/runs", json={"params": {}})["id"])
    assert "no new edition" in str(again)


def test_the_ready_made_dashboard_shows_it(users, households, suffix):
    eng = users["engineer"]
    board = eng.ok("POST", "/dashboard-templates/how-americans-live", json={"name": f"Living {suffix}"})
    results = eng.ok("POST", f"/dashboards/{board['id']}/refresh", json={})["results"]
    assert {r["status"] for r in results.values()} == {"ok"}, results
    assert all(r["rows"] for r in results.values())
