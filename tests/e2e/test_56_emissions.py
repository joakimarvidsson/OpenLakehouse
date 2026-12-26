"""CO2 and greenhouse gases of countries from Bronze to Gold (ADR-0163), on rows of the Global Carbon Budget."""

from __future__ import annotations

import pytest


def sql(api, q: str) -> list[list]:
    return api.ok("POST", "/sql/execute", json={"sql": q, "engine": "duckdb"})["rows"]


@pytest.fixture(scope="module")
def emissions(users) -> dict:
    eng = users["engineer"]
    return eng.assert_succeeded(eng.ok("POST", "/pipelines/emissions_medallion/runs", json={"params": {}})["id"])


def test_countries_rank_without_the_world_among_them(users, emissions):
    rows = sql(
        users["analyst"],
        "SELECT a.area_name, round(y.co2_tonnes / 1e9, 1)::DOUBLE FROM lakehouse.gld_emissions.fct_area_year y "
        "JOIN lakehouse.gld_emissions.dim_area a USING (area_code) WHERE a.kind = 'country' AND y.year = 2025 "
        "ORDER BY y.co2_tonnes DESC NULLS LAST LIMIT 3",
    )
    assert rows == [["China", 12.4], ["United States", 5.0], ["India", 3.2]]


def test_the_ready_made_dashboard_shows_them(users, emissions, suffix):
    eng = users["engineer"]
    board = eng.ok("POST", "/dashboard-templates/emissions", json={"name": f"Emissions {suffix}"})
    results = eng.ok("POST", f"/dashboards/{board['id']}/refresh", json={})["results"]
    assert {r["status"] for r in results.values()} == {"ok"}, results
    ids = {w["title"]: w["id"] for w in board["widgets"]}
    assert results[ids["Newest year"]]["rows"] == [["Dec 2025"]]
    assert len(results[ids["CO2 per person in the newest year (tonnes)"]]["rows"]) > 200
