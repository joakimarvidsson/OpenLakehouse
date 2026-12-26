"""Storms and earthquakes from Bronze to Gold (ADR-0161), on rows recorded from NOAA and the US Geological Survey."""

from __future__ import annotations

import pytest


def sql(api, q: str) -> list[list]:
    return api.ok("POST", "/sql/execute", json={"sql": q, "engine": "duckdb"})["rows"]


@pytest.fixture(scope="module")
def hazards(users) -> dict:
    eng = users["engineer"]
    return eng.assert_succeeded(eng.ok("POST", "/pipelines/hazards_medallion/runs", json={"params": {}})["id"])


def test_a_storm_has_its_county_and_an_earthquake_its_country(users, hazards):
    rows = sql(
        users["analyst"],
        "SELECT d.place, d.region, max(s.deaths) FROM lakehouse.gld_hazards.fct_severe_storm s "
        "JOIN lakehouse.gld_hazards.dim_place d USING (place_code) "
        "WHERE s.day = DATE '2025-07-04' AND s.state_code = 'TX' GROUP BY ALL ORDER BY 3 DESC LIMIT 1",
    )
    assert rows == [["Kerr, Texas", "South", 61]]
    rows = sql(
        users["analyst"],
        "SELECT d.place, d.country_code, e.magnitude FROM lakehouse.gld_hazards.fct_earthquake e "
        "JOIN lakehouse.gld_hazards.dim_place d USING (place_code) ORDER BY 3 DESC LIMIT 1",
    )
    assert rows == [["Russia", "RUS", 8.8]]


def test_the_ready_made_dashboard_shows_them(users, hazards, suffix):
    eng = users["engineer"]
    board = eng.ok("POST", "/dashboard-templates/storms-and-earthquakes", json={"name": f"Storms {suffix}"})
    results = eng.ok("POST", f"/dashboards/{board['id']}/refresh", json={})["results"]
    assert {r["status"] for r in results.values()} == {"ok"}, results
    ids = {w["title"]: w["id"] for w in board["widgets"]}
    assert results[ids["Newest month of storms"]]["rows"] == [["Aug 2026"]]
    assert len(results[ids["Damage by state in the last ten years (billion USD)"]]["rows"]) >= 45
