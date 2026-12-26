"""US counties from Bronze to Gold (ADR-0162), on rows recorded from the BEA, the Census Bureau and the FHFA."""

from __future__ import annotations

import pytest


def sql(api, q: str) -> list[list]:
    return api.ok("POST", "/sql/execute", json={"sql": q, "engine": "duckdb"})["rows"]


@pytest.fixture(scope="module")
def counties(users) -> dict:
    eng = users["engineer"]
    return eng.assert_succeeded(eng.ok("POST", "/pipelines/us_counties_medallion/runs", json={"params": {}})["id"])


def test_a_county_has_its_people_income_and_place(users, counties):
    rows = sql(
        users["analyst"],
        "SELECT d.place, d.region, y.population, y.income_per_person_usd::BIGINT "
        "FROM lakehouse.gld_us_counties.fct_county_year y JOIN lakehouse.gld_us_counties.dim_county d "
        "USING (county_code) WHERE y.year = 2025 ORDER BY 4 DESC LIMIT 1",
    )
    assert [r[0] for r in rows] == ["Teton, Wyoming"] and rows[0][3] == 573580


def test_the_ready_made_dashboard_shows_them(users, counties, suffix):
    eng = users["engineer"]
    board = eng.ok("POST", "/dashboard-templates/us-counties", json={"name": f"Counties {suffix}"})
    results = eng.ok("POST", f"/dashboards/{board['id']}/refresh", json={})["results"]
    assert {r["status"] for r in results.values()} == {"ok"}, results
    ids = {w["title"]: w["id"] for w in board["widgets"]}
    assert results[ids["Newest count of people"]]["rows"] == [["Jul 2025"]]
    assert len(results[ids["Income per person by state (USD)"]]["rows"]) == 51
