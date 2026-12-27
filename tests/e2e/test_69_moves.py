"""Moves and incomes in the USA, from Bronze to Gold (ADR-0186), on real rows of five states."""

from __future__ import annotations

import pytest

PARAMS = {"params": {"first_year": 2021}}


@pytest.fixture(scope="module")
def moves(users) -> dict:
    eng = users["engineer"]
    return eng.assert_succeeded(eng.ok("POST", "/pipelines/moves_medallion/runs", json=PARAMS)["id"])


def _ask(who, sql: str) -> list:
    return who.ok("POST", "/sql/execute", json={"sql": sql, "engine": "duckdb"})["rows"]


def test_who_leaves_a_state_comes_to_another_one(users, moves):
    rows = _ask(
        users["analyst"],
        "SELECT year, count(*), sum(net_people), sum(came_people) FROM lakehouse.gld_moves.fct_state_year "
        "GROUP BY 1 ORDER BY 1",
    )
    assert [r[0] for r in rows] == [2021, 2022, 2023]
    assert all(r[1] == 51 and abs(int(r[2])) < 50 and int(r[3]) > 5_000_000 for r in rows), rows


def test_a_move_has_two_places_with_names(users, moves):
    rows = _ask(
        users["analyst"],
        "SELECT a.county, b.county, m.people FROM lakehouse.gld_moves.fct_county_move m "
        "JOIN lakehouse.gld_moves.dim_county a ON a.county_code = m.from_county "
        "JOIN lakehouse.gld_moves.dim_county b ON b.county_code = m.to_county "
        "WHERE m.year = 2023 ORDER BY m.people DESC LIMIT 1",
    )
    assert rows == [["Miami-Dade County", "Broward County", 29098]]


def test_a_second_run_loads_the_same(users, moves):
    eng, query = users["engineer"], "SELECT * FROM lakehouse.gld_moves.fct_state_year ORDER BY 1, 2"
    before = _ask(users["analyst"], query)
    eng.assert_succeeded(eng.ok("POST", "/pipelines/moves_medallion/runs", json=PARAMS)["id"])
    assert _ask(users["analyst"], query) == before


def test_a_wrong_first_year_is_refused_at_once(users):
    r = users["engineer"].c.post("/pipelines/moves_medallion/runs", json={"params": {"first_year": 1990}})
    assert r.status_code in (400, 422) and "first_year" in r.text


def test_the_ready_made_dashboard_shows_them(users, moves, suffix):
    eng = users["engineer"]
    board = eng.ok("POST", "/dashboard-templates/moves-and-incomes", json={"name": f"Moves {suffix}"})
    results = eng.ok("POST", f"/dashboards/{board['id']}/refresh", json={})["results"]
    assert {r["status"] for r in results.values()} == {"ok"}, results
    ids = {w["title"]: w["id"] for w in board["widgets"]}
    assert results[ids["Lost the most people"]]["rows"] == [["CA -200,547"]]
    assert all(r["rows"] for r in results.values()), results
