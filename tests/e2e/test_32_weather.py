"""Real data from Bronze to a star schema in Gold (ADR-0115). The suite asks its own copy of real measurements, recorded
from NOAA, so that it does not depend on NOAA being up; ``.github/workflows/live-data.yml`` asks NOAA itself."""

from __future__ import annotations

import pytest

PARAMS = {
    "days": 32,
    "end_date": "2026-02-15",
    "stations": "USW00003017,USW00003940,USW00012839,USW00023174,USW00094728",
}
FACT, DIM = "lakehouse.gld_weather.fct_daily_weather", "lakehouse.gld_weather.dim_location"


def sql(api, q: str) -> list[list]:
    return api.ok("POST", "/sql/execute", json={"sql": q, "engine": "duckdb"})["rows"]


@pytest.fixture(scope="module")
def weather(users) -> dict:
    eng = users["engineer"]
    return eng.assert_succeeded(eng.ok("POST", "/pipelines/weather_medallion/runs", json={"params": PARAMS})["id"])


def test_facts_join_to_a_location(users, weather):
    assert [s["rows_out"] for s in weather["steps"]] == [160, 160, 160]
    a = users["analyst"]
    joined = f"{FACT} JOIN {DIM} USING (location_id)"
    assert sql(a, f"SELECT count(*) FROM {FACT}") == sql(a, f"SELECT count(*) FROM {joined}") == [[160]]
    assert sql(
        a, f"SELECT city, state, region, tmax_c FROM {joined} WHERE observed_on = DATE '2026-02-10' ORDER BY 1"
    ) == [
        ["Denver", "Colorado", "West", 7.8],
        ["Jackson", "Mississippi", "South", 22.8],
        ["Los Angeles", "California", "West", 18.3],
        ["Miami", "Florida", "South", 24.4],
        ["New York", "New York", "Northeast", 2.8],
    ]
    assert sql(a, "SELECT count(*) FROM lakehouse.slv_weather.daily_rejects")[0][0] >= 2


def test_running_it_again_changes_nothing(users, weather):
    eng = users["engineer"]
    q = f"SELECT count(*), round(sum(tmax_c), 1), round(sum(precipitation_mm), 1) FROM {FACT}"
    before = sql(eng, q)
    again = eng.ok("POST", "/pipelines/weather_medallion/runs", json={"params": {**PARAMS, "days": 5}})
    eng.assert_succeeded(again["id"])
    assert sql(eng, q) == before


def test_the_ready_made_dashboard_shows_it(users, weather, suffix):
    eng = users["engineer"]
    board = eng.ok("POST", "/dashboard-templates/weather-overview", json={"name": f"Weather {suffix}"})
    results = eng.ok("POST", f"/dashboards/{board['id']}/refresh", json={})["results"]
    assert {r["status"] for r in results.values()} == {"ok"}, results
    ids = {w["title"]: w["id"] for w in board["widgets"]}
    assert results[ids["Locations"]]["rows"] == [[5]] and results[ids["Newest day"]]["rows"] == [["2026-02-15"]]


def test_wrong_parameters_are_refused_before_a_run(users):
    for bad in ({"stations": "CA001012550"}, {"days": 0}, {"start_date": "2026-02-02", "end_date": "2026-02-01"}):
        assert users["engineer"].post("/pipelines/weather_medallion/runs", json={"params": bad}).status_code == 422
    assert users["viewer"].post("/pipelines/weather_medallion/runs", json={"params": PARAMS}).status_code == 403
