"""Hurricanes (ADR-0248): Bronze to Gold on recorded tracks of the National Hurricane Center since 1975."""

from __future__ import annotations

import pytest


@pytest.fixture(scope="module")
def hurricanes(users) -> dict:
    eng = users["engineer"]
    return eng.assert_succeeded(eng.ok("POST", "/pipelines/hurricanes_medallion/runs", json={"params": {}})["id"])


def test_where_a_hurricane_came_ashore(users, hurricanes):
    sql = (
        "SELECT place, fct_landfall.category, wind_mph FROM lakehouse.gld_hurricanes.fct_landfall "
        "JOIN lakehouse.gld_hurricanes.fct_storm USING (storm_id) WHERE name = 'Katrina' AND fct_storm.season = 2005 "
        "ORDER BY landfall_no"
    )
    rows = users["analyst"].ok("POST", "/sql/execute", json={"sql": sql, "engine": "duckdb"})["rows"]
    assert rows == [["Florida", 1, 80], ["Louisiana", 3, 125], ["Louisiana", 3, 120]]


def test_tracks_that_did_not_change_are_not_read_again(users, hurricanes):
    eng = users["engineer"]
    again = eng.assert_succeeded(eng.ok("POST", "/pipelines/hurricanes_medallion/runs", json={"params": {}})["id"])
    ingest = next(s for s in again["steps"] if s["name"] == "ingest")
    assert ingest["rows_out"] == 0


def test_the_ready_made_dashboard_shows_it(users, hurricanes, suffix):
    eng = users["engineer"]
    board = eng.ok("POST", "/dashboard-templates/hurricanes", json={"name": f"Hurricanes {suffix}"})
    results = eng.ok("POST", f"/dashboards/{board['id']}/refresh", json={})["results"]
    assert {r["status"] for r in results.values()} == {"ok"}, results
    assert all(r["rows"] for r in results.values())
