"""US state profiles (ADR-0235): Gold of other pipelines in one row for each state, on recorded rows."""

from __future__ import annotations

import pytest


@pytest.fixture(scope="module")
def profiles(users) -> dict:
    eng = users["engineer"]
    for name in ("us_counties_medallion", "households_medallion", "state_profiles"):
        run = eng.assert_succeeded(eng.ok("POST", f"/pipelines/{name}/runs", json={"params": {}})["id"])
    return run


def _ask(who, sql: str) -> list:
    return who.ok("POST", "/sql/execute", json={"sql": sql, "engine": "duckdb"})["rows"]


def test_a_state_has_figures_of_several_pipelines_in_one_row(users, profiles):
    ((states, both),) = _ask(
        users["analyst"],
        "SELECT count(*), count(*) FILTER (p.population > 0 AND p.rent_usd > 0) "
        "FROM lakehouse.gld_state_profiles.fct_state_profile p "
        "JOIN lakehouse.gld_state_profiles.dim_state d USING (state_code)",
    )
    assert states >= both > 0


def test_the_ready_made_dashboard_shows_them(users, profiles, suffix):
    eng = users["engineer"]
    board = eng.ok("POST", "/dashboard-templates/state-profiles", json={"name": f"States {suffix}"})
    results = eng.ok("POST", f"/dashboards/{board['id']}/refresh", json={})["results"]
    assert {r["status"] for r in results.values()} == {"ok"}, results
    ids = {w["title"]: w["id"] for w in board["widgets"]}
    assert results[ids["What the figures are"]]["rows"]
