"""International football (ADR-0213): Bronze to Gold on real rows of the source."""

from __future__ import annotations

import pytest


@pytest.fixture(scope="module")
def football(users) -> dict:
    eng = users["engineer"]
    return eng.assert_succeeded(eng.ok("POST", "/pipelines/football_medallion/runs", json={"params": {}})["id"])


def ask(users, sql: str) -> list[list]:
    return users["analyst"].ok("POST", "/sql/execute", json={"sql": sql, "engine": "duckdb"})["rows"]


def test_the_last_world_cup_final(users, football):
    rows = ask(
        users,
        "SELECT home_team, away_team, home_goals, away_goals, winner FROM lakehouse.gld_football.fct_match "
        "WHERE tournament = 'FIFA World Cup' AND year = 2026 ORDER BY date DESC LIMIT 1",
    )
    assert rows == [["Spain", "Argentina", 1, 0, "Spain"]]


def test_both_sides_of_a_pair_agree(users, football):
    rows = ask(
        users,
        "SELECT a.won = b.lost AND a.win_pct = b.loss_pct FROM lakehouse.gld_football.fct_pair a "
        "JOIN lakehouse.gld_football.fct_pair b ON a.team = b.opponent AND a.opponent = b.team "
        "WHERE a.team = 'Brazil' AND a.opponent = 'France'",
    )
    assert rows == [[True]]


def test_the_ready_made_dashboard_shows_it(users, football, suffix):
    eng = users["engineer"]
    board = eng.ok("POST", "/dashboard-templates/football", json={"name": f"Football {suffix}"})
    results = eng.ok("POST", f"/dashboards/{board['id']}/refresh", json={})["results"]
    assert {r["status"] for r in results.values()} == {"ok"}, results
    assert all(r["rows"] for r in results.values())
