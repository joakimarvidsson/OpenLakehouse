"""Rocket launches and objects in orbit (ADR-0241): Bronze to Gold on recorded rows of the catalogue GCAT."""

from __future__ import annotations

import pytest


@pytest.fixture(scope="module")
def space(users) -> dict:
    eng = users["engineer"]
    return eng.assert_succeeded(eng.ok("POST", "/pipelines/space_medallion/runs", json={"params": {}})["id"])


def _ask(who, sql: str) -> list:
    return who.ok("POST", "/sql/execute", json={"sql": sql, "engine": "duckdb"})["rows"]


def test_a_launch_has_its_place_on_the_map(users, space):
    rows = _ask(
        users["analyst"],
        "SELECT s.launch_site, s.country, s.latitude, l.country FROM lakehouse.gld_space.fct_launch l "
        "JOIN lakehouse.gld_space.dim_site s USING (site_code) WHERE l.launch_id = '1957 ALP'",
    )
    assert rows == [["Baikonur", "Kazakhstan", 46.0, "Soviet Union"]]


def test_files_that_did_not_change_are_not_read_again(users, space):
    eng = users["engineer"]
    again = eng.assert_succeeded(eng.ok("POST", "/pipelines/space_medallion/runs", json={"params": {}})["id"])
    ingest = next(s for s in again["steps"] if s["name"] == "ingest")
    assert ingest["rows_out"] == 0


def test_the_ready_made_dashboard_shows_it(users, space, suffix):
    eng = users["engineer"]
    board = eng.ok("POST", "/dashboard-templates/space", json={"name": f"Space {suffix}"})
    results = eng.ok("POST", f"/dashboards/{board['id']}/refresh", json={})["results"]
    assert {r["status"] for r in results.values()} == {"ok"}, results
    assert all(r["rows"] for r in results.values())
