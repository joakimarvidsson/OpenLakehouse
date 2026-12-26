"""Countries of the world from Bronze to Gold (ADR-0125), on a part of the World Bank's own data that was recorded."""

from __future__ import annotations

import pytest


def sql(api, q: str) -> list[list]:
    return api.ok("POST", "/sql/execute", json={"sql": q, "engine": "duckdb"})["rows"]


@pytest.fixture(scope="module")
def countries(users) -> dict:
    eng = users["engineer"]
    run = eng.ok("POST", "/pipelines/countries_medallion/runs", json={"params": {}})
    return eng.assert_succeeded(run["id"])


def test_figures_join_to_their_country(users, countries):
    a = users["analyst"]
    assert sql(
        a,
        "SELECT country_name, region, capital, population::BIGINT FROM lakehouse.gld_countries.fct_country_year "
        "JOIN lakehouse.gld_countries.dim_country USING (country_code) "
        "WHERE year = 2024 AND NOT is_group ORDER BY population DESC LIMIT 2",
    ) == [
        ["India", "South Asia", "New Delhi", 1450935791],
        ["China", "East Asia & Pacific", "Beijing", 1408975000],
    ]
    fact = "lakehouse.gld_countries.fct_country_indicator"
    joined = (
        f"{fact} JOIN lakehouse.gld_countries.dim_country USING (country_code) "
        "JOIN lakehouse.gld_countries.dim_indicator USING (indicator_code)"
    )
    assert sql(a, f"SELECT count(*) FROM {joined}") == sql(a, f"SELECT count(*) FROM {fact}")


def test_the_ready_made_dashboard_shows_them(users, countries, suffix):
    eng = users["engineer"]
    board = eng.ok("POST", "/dashboard-templates/countries", json={"name": f"Countries {suffix}"})
    results = eng.ok("POST", f"/dashboards/{board['id']}/refresh", json={})["results"]
    assert {r["status"] for r in results.values()} == {"ok"}, results
    ids = {w["title"]: w["id"] for w in board["widgets"]}
    assert len(results[ids["Countries"]]["rows"]) == 12


def test_the_same_edition_is_not_loaded_twice(users, countries):
    eng, a = users["engineer"], users["analyst"]
    q = "SELECT count(*) FROM lakehouse.gld_countries.fct_country_indicator"
    before = sql(a, q)
    run = eng.assert_succeeded(eng.ok("POST", "/pipelines/countries_medallion/runs", json={"params": {}})["id"])
    assert run["steps"][0]["rows_out"] == 0 and sql(a, q) == before
