"""US flights from Bronze to Gold (ADR-0171), on real flights recorded from the Bureau of Transportation Statistics."""

from __future__ import annotations

import pytest

PARAMS = {"months": 2, "end_month": "2026-10"}


@pytest.fixture(scope="module")
def flights(users) -> dict:
    eng = users["engineer"]
    return eng.assert_succeeded(eng.ok("POST", "/pipelines/flights_medallion/runs", json={"params": PARAMS})["id"])


def test_flights_are_counted_by_place(users, flights):
    q = (
        "SELECT d.city, d.country_code, count(*) FROM lakehouse.gld_flights.fct_flight f "
        "JOIN lakehouse.gld_flights.dim_airport d ON d.airport_code = f.origin_code "
        "WHERE f.month = '2026-10-01' AND d.country_code <> 'USA' GROUP BY ALL ORDER BY 3 DESC LIMIT 1"
    )
    ((city, country, n),) = users["analyst"].ok("POST", "/sql/execute", json={"sql": q, "engine": "duckdb"})["rows"]
    assert (city, country) == ("San Juan", "PRI") and n > 300


def test_a_second_run_loads_nothing(users, flights):
    eng = users["engineer"]
    run = eng.ok("POST", "/pipelines/flights_medallion/runs", json={"params": PARAMS})
    done = eng.assert_succeeded(run["id"])
    assert "0 months are new" in str(done)


def test_the_ready_made_dashboard_shows_them(users, flights, suffix):
    eng = users["engineer"]
    board = eng.ok("POST", "/dashboard-templates/flights", json={"name": f"Flights {suffix}"})
    results = eng.ok("POST", f"/dashboards/{board['id']}/refresh", json={})["results"]
    assert {r["status"] for r in results.values()} == {"ok"}, results
    ids = {w["title"]: w["id"] for w in board["widgets"]}
    assert results[ids["Newest month"]]["rows"] == [["Oct 2026"]]
    assert len(results[ids["Airlines: arrived on time (%)"]]["rows"]) >= 10
