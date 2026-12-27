"""US air quality, from Bronze to Gold (ADR-0184), on real rows of four small states."""

from __future__ import annotations

import pytest

PARAMS = {"params": {"first_year": 2020}}


@pytest.fixture(scope="module")
def air(users) -> dict:
    eng = users["engineer"]
    return eng.assert_succeeded(eng.ok("POST", "/pipelines/air_medallion/runs", json=PARAMS)["id"])


def _ask(who, sql: str) -> list:
    return who.ok("POST", "/sql/execute", json={"sql": sql, "engine": "duckdb"})["rows"]


def test_each_day_has_a_station_with_a_place(users, air):
    ((days, placed, states),) = _ask(
        users["analyst"],
        "SELECT count(*), count(s.latitude), count(DISTINCT s.state) FROM lakehouse.gld_air.fct_county_day f "
        "LEFT JOIN lakehouse.gld_air.dim_station s USING (station_id)",
    )
    assert int(days) == int(placed) > 50_000 and states == 4


def test_a_trend_has_the_same_stations_in_all_years(users, air):
    rows = _ask(
        users["analyst"],
        "SELECT pollutant, count(DISTINCT stations), min(year), max(year) FROM lakehouse.gld_air.fct_trend "
        "WHERE since = 2020 GROUP BY 1",
    )
    assert {r[0] for r in rows} >= {"ozone", "PM2.5"} and all(r[1:] == [1, 2020, 2025] for r in rows), rows


def test_places_join_by_distance(users, air):
    """The closest other station of each one (ADR-0185), which no key could tell."""
    rows = _ask(
        users["analyst"],
        "SELECT a.station_id, a.state_code, arg_min(b.state_code, distance_km(a.latitude, a.longitude, b.latitude, "
        "b.longitude)), min(distance_km(a.latitude, a.longitude, b.latitude, b.longitude)) "
        "FROM lakehouse.gld_air.dim_station a JOIN lakehouse.gld_air.dim_station b "
        "ON b.latitude BETWEEN a.latitude - 1 AND a.latitude + 1 AND a.station_id <> b.station_id GROUP BY 1, 2",
    )
    assert len(rows) > 300 and all(0 <= r[3] < 150 for r in rows)
    assert sum(r[1] == r[2] for r in rows) > 0.95 * len(rows)


def test_a_second_run_loads_the_same(users, air):
    eng, query = users["engineer"], "SELECT * FROM lakehouse.gld_air.fct_state_year ORDER BY 1, 2"
    before = _ask(users["analyst"], query)
    eng.assert_succeeded(eng.ok("POST", "/pipelines/air_medallion/runs", json=PARAMS)["id"])
    assert _ask(users["analyst"], query) == before


def test_a_wrong_first_year_is_refused_at_once(users):
    r = users["engineer"].c.post("/pipelines/air_medallion/runs", json={"params": {"first_year": 1960}})
    assert r.status_code in (400, 422) and "first_year" in r.text


def test_the_ready_made_dashboard_shows_them(users, air, suffix):
    eng = users["engineer"]
    board = eng.ok("POST", "/dashboard-templates/air-quality", json={"name": f"Air {suffix}"})
    results = eng.ok("POST", f"/dashboards/{board['id']}/refresh", json={})["results"]
    assert {r["status"] for r in results.values()} == {"ok"}, results
    ids = {w["title"]: w["id"] for w in board["widgets"]}
    assert results[ids["Ozone"]]["rows"][0][0].endswith(" % since 2020")
    assert all(r["rows"] for r in results.values()), results
