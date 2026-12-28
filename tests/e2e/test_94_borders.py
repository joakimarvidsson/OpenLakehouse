"""Who enters the USA by land (ADR-0247): Bronze to Gold on recorded counts of eleven border crossings."""

from __future__ import annotations

import pytest


@pytest.fixture(scope="module")
def borders(users) -> dict:
    eng = users["engineer"]
    return eng.assert_succeeded(eng.ok("POST", "/pipelines/borders_medallion/runs", json={"params": {}})["id"])


def test_the_busiest_crossing_and_its_place(users, borders):
    sql = (
        "SELECT f.port, f.people, d.state_code, d.country FROM lakehouse.gld_borders.fct_port f "
        "JOIN lakehouse.gld_borders.dim_port d USING (port_code) WHERE rank_people = 1"
    )
    rows = users["analyst"].ok("POST", "/sql/execute", json={"sql": sql, "engine": "duckdb"})["rows"]
    assert rows == [["San Ysidro, California", 33731045, "CA", "Mexico"]]


def test_counts_that_did_not_change_are_not_read_again(users, borders):
    eng = users["engineer"]
    again = eng.assert_succeeded(eng.ok("POST", "/pipelines/borders_medallion/runs", json={"params": {}})["id"])
    ingest = next(s for s in again["steps"] if s["name"] == "ingest")
    assert ingest["rows_out"] == 0


def test_the_ready_made_dashboard_shows_it(users, borders, suffix):
    eng = users["engineer"]
    board = eng.ok("POST", "/dashboard-templates/borders", json={"name": f"Borders {suffix}"})
    results = eng.ok("POST", f"/dashboards/{board['id']}/refresh", json={})["results"]
    assert {r["status"] for r in results.values()} == {"ok"}, results
    assert all(r["rows"] for r in results.values())
