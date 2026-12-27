"""Country profiles (ADR-0203): Gold of other pipelines in one row for each country, on recorded rows."""

from __future__ import annotations

import pytest


@pytest.fixture(scope="module")
def profiles(users) -> dict:
    eng = users["engineer"]
    for name in ("countries_medallion", "electricity_medallion", "country_profiles"):
        run = eng.assert_succeeded(eng.ok("POST", f"/pipelines/{name}/runs", json={"params": {}})["id"])
    return run


def _ask(who, sql: str) -> list:
    return who.ok("POST", "/sql/execute", json={"sql": sql, "engine": "duckdb"})["rows"]


def test_a_country_has_figures_of_several_pipelines_in_one_row(users, profiles):
    ((countries, both),) = _ask(
        users["analyst"],
        "SELECT count(*), count(*) FILTER (p.population > 0 AND p.clean_pct IS NOT NULL) "
        "FROM lakehouse.gld_country_profiles.fct_country_profile p "
        "JOIN lakehouse.gld_countries.dim_country d USING (country_code)",
    )
    assert countries >= both > 0


def test_the_ready_made_dashboard_shows_them(users, profiles, suffix):
    eng = users["engineer"]
    board = eng.ok("POST", "/dashboard-templates/country-profiles", json={"name": f"Countries {suffix}"})
    results = eng.ok("POST", f"/dashboards/{board['id']}/refresh", json={})["results"]
    assert {r["status"] for r in results.values()} == {"ok"}, results
    ids = {w["title"]: w["id"] for w in board["widgets"]}
    assert results[ids["What the figures are"]]["rows"]
