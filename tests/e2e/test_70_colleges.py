"""Colleges in the USA, from Bronze to Gold (ADR-0187), on real rows of five states."""

from __future__ import annotations

import pytest

PARAMS = {"params": {"first_year": 2021}}


@pytest.fixture(scope="module")
def colleges(users) -> dict:
    eng = users["engineer"]
    return eng.assert_succeeded(eng.ok("POST", "/pipelines/colleges_medallion/runs", json=PARAMS)["id"])


def _ask(who, sql: str) -> list:
    return who.ok("POST", "/sql/execute", json={"sql": sql, "engine": "duckdb"})["rows"]


def test_a_college_has_a_place_and_its_newest_figures(users, colleges):
    rows = _ask(
        users["analyst"],
        "SELECT d.college, d.city, round(d.latitude, 1), f.students, f.completion_pct > 90 "
        "FROM lakehouse.gld_colleges.fct_college f JOIN lakehouse.gld_colleges.dim_college d USING (college_id) "
        "WHERE d.state_code = 'RI' ORDER BY f.earnings_10y_usd DESC NULLS LAST LIMIT 1",
    )
    assert rows == [["Bryant University", "Smithfield", 41.9, 3194, False]]


def test_what_a_degree_pays_in_the_whole_country(users, colleges):
    rows = _ask(
        users["analyst"],
        "SELECT p.program, f.earnings_4y_usd FROM lakehouse.gld_colleges.fct_usa_program f "
        "JOIN lakehouse.gld_colleges.dim_program p USING (program_code) "
        "WHERE f.degree = 'bachelor' AND p.program_code IN ('11.07', '50.05') ORDER BY 2 DESC",
    )
    assert rows == [["Computer Science", 107009], ["Drama/Theatre Arts and Stagecraft", 39775]]


def test_a_second_run_loads_nothing_new(users, colleges):
    eng, query = users["engineer"], "SELECT * FROM lakehouse.gld_colleges.fct_college_year ORDER BY 1, 2"
    before = _ask(users["analyst"], query)
    eng.assert_succeeded(eng.ok("POST", "/pipelines/colleges_medallion/runs", json=PARAMS)["id"])
    assert _ask(users["analyst"], query) == before


def test_a_wrong_first_year_is_refused_at_once(users):
    r = users["engineer"].c.post("/pipelines/colleges_medallion/runs", json={"params": {"first_year": 1990}})
    assert r.status_code in (400, 422) and "first_year" in r.text


def test_the_ready_made_dashboard_shows_them(users, colleges, suffix):
    eng = users["engineer"]
    board = eng.ok("POST", "/dashboard-templates/colleges", json={"name": f"Colleges {suffix}"})
    results = eng.ok("POST", f"/dashboards/{board['id']}/refresh", json={})["results"]
    assert {r["status"] for r in results.values()} == {"ok"}, results
    ids = {w["title"]: w["id"] for w in board["widgets"]}
    assert results[ids["Newest year with students"]]["rows"] == [["2024 to 2025"]]
    assert all(r["rows"] for r in results.values()), results
