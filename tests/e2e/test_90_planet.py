"""How the planet changes (ADR-0238): Bronze to Gold on recorded files of the sources."""

from __future__ import annotations

import pytest


@pytest.fixture(scope="module")
def planet(users) -> dict:
    eng = users["engineer"]
    return eng.assert_succeeded(eng.ok("POST", "/pipelines/planet_medallion/runs", json={"params": {}})["id"])


def _ask(who, sql: str) -> list:
    return who.ok("POST", "/sql/execute", json={"sql": sql, "engine": "duckdb"})["rows"]


def test_the_warmest_year_and_what_was_in_the_air(users, planet):
    rows = _ask(
        users["analyst"],
        "SELECT year, warmer_than_1850_1900_c, co2_ppm > 420 FROM lakehouse.gld_planet.fct_year WHERE warmest_rank = 1",
    )
    assert rows == [[2024, 1.43, True]]


def test_the_arctic_warms_fastest(users, planet):
    ((zone, latitude),) = _ask(
        users["analyst"],
        "SELECT z.zone, z.latitude_from FROM lakehouse.gld_planet.fct_temperature_year t "
        "JOIN lakehouse.gld_planet.dim_zone z USING (zone_code) WHERE t.year = 2025 ORDER BY t.mean_10y_c DESC LIMIT 1",
    )
    assert zone.startswith("Arctic") and latitude == 60


def test_the_ready_made_dashboard_shows_it(users, planet, suffix):
    eng = users["engineer"]
    board = eng.ok("POST", "/dashboard-templates/planet", json={"name": f"Planet {suffix}"})
    results = eng.ok("POST", f"/dashboards/{board['id']}/refresh", json={})["results"]
    assert {r["status"] for r in results.values()} == {"ok"}, results
    assert all(r["rows"] for r in results.values())
