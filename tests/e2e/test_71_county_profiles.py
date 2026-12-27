"""US county profiles (ADR-0188): Gold of other pipelines in one row for each county, on recorded rows."""

from __future__ import annotations

import pytest


@pytest.fixture(scope="module")
def profiles(users) -> dict:
    eng = users["engineer"]
    for name, params in (
        ("us_counties_medallion", {}),
        ("moves_medallion", {"first_year": 2021}),
        ("climate_medallion", {}),
        ("businesses_medallion", {}),
        ("homes_medallion", {}),
    ):
        eng.assert_succeeded(eng.ok("POST", f"/pipelines/{name}/runs", json={"params": params})["id"])
    return eng.assert_succeeded(eng.ok("POST", "/pipelines/county_profiles/runs", json={"params": {}})["id"])


def _ask(who, sql: str) -> list:
    return who.ok("POST", "/sql/execute", json={"sql": sql, "engine": "duckdb"})["rows"]


def test_a_county_has_figures_of_several_pipelines_in_one_row(users, profiles):
    rows = _ask(
        users["analyst"],
        "SELECT d.place, p.income_per_person_usd::BIGINT, p.high_income_pct > 20 "
        "FROM lakehouse.gld_places.fct_county_profile p JOIN lakehouse.gld_places.dim_county d USING (county_code) "
        "WHERE p.high_income_pct IS NOT NULL ORDER BY 2 DESC LIMIT 1",
    )
    assert rows == [["Teton, Wyoming", 573580, True]]


def test_the_climate_is_in_the_same_row(users, profiles):
    rows = _ask(
        users["analyst"],
        "SELECT p.place, p.july_high_c > p.january_low_c + 5, p.precipitation_mm > 0, p.population > 0 "
        "FROM lakehouse.gld_places.fct_county_profile p WHERE p.july_high_c IS NOT NULL",
    )
    assert len(rows) >= 10 and all(r[1:] == [True, True, True] for r in rows), rows


def test_a_county_has_others_that_are_like_it(users, profiles):
    rows = _ask(
        users["analyst"],
        "SELECT count(DISTINCT s.county_code), max(s.place_in_list), min(s.figures) "
        "FROM lakehouse.gld_places.fct_similar_county s "
        "JOIN lakehouse.gld_places.dim_county d ON d.county_code = s.similar_county",
    )
    assert rows[0][0] > 50 and rows[0][1] == 10 and rows[0][2] >= 6


def test_the_ready_made_dashboard_shows_them(users, profiles, suffix):
    eng = users["engineer"]
    board = eng.ok("POST", "/dashboard-templates/county-profiles", json={"name": f"Places {suffix}"})
    results = eng.ok("POST", f"/dashboards/{board['id']}/refresh", json={})["results"]
    assert {r["status"] for r in results.values()} == {"ok"}, results
    ids = {w["title"]: w["id"] for w in board["widgets"]}
    assert results[ids["What the figures are"]]["rows"]
    (map_,) = [w for w in board["widgets"] if w["chart"]["type"] == "map"]
    assert map_["chart"]["places"] == "us_counties"
    assert all(len(code) == 5 for code, _ in results[map_["id"]]["rows"])
