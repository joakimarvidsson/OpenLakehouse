"""Occupations and AI (ADR-0253): Bronze to Gold on 50 recorded occupations of O*NET and of the index of AI use."""

from __future__ import annotations

import pytest


@pytest.fixture(scope="module")
def occupations(users) -> dict:
    eng = users["engineer"]
    return eng.assert_succeeded(eng.ok("POST", "/pipelines/occupations_medallion/runs", json={"params": {}})["id"])


def test_where_ai_is_used_the_most(users, occupations):
    sql = (
        "SELECT f.occupation, f.ai_exposure_pct, d.soc_code FROM lakehouse.gld_occupations.fct_occupation f "
        "JOIN lakehouse.gld_occupations.dim_occupation d USING (occupation_code) WHERE f.ai_exposure_rank = 1"
    )
    rows = users["analyst"].ok("POST", "/sql/execute", json={"sql": sql, "engine": "duckdb"})["rows"]
    assert rows == [["Computer Programmers", 74.51, "15-1251"]]


def test_versions_that_are_here_are_not_read_again(users, occupations):
    eng = users["engineer"]
    again = eng.assert_succeeded(eng.ok("POST", "/pipelines/occupations_medallion/runs", json={"params": {}})["id"])
    assert next(s for s in again["steps"] if s["name"] == "ingest")["rows_out"] == 0


def test_the_ready_made_dashboard_shows_it(users, occupations, suffix):
    eng = users["engineer"]
    board = eng.ok("POST", "/dashboard-templates/occupations", json={"name": f"Occupations {suffix}"})
    results = eng.ok("POST", f"/dashboards/{board['id']}/refresh", json={})["results"]
    assert {r["status"] for r in results.values()} == {"ok"}, results
    assert all(r["rows"] for r in results.values())
