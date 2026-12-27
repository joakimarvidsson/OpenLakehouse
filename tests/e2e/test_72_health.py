"""Health in the USA (ADR-0189): Bronze to Gold on recorded rows of the CDC."""

from __future__ import annotations

import pytest


@pytest.fixture(scope="module")
def health(users) -> dict:
    eng = users["engineer"]
    return eng.assert_succeeded(eng.ok("POST", "/pipelines/health_medallion/runs", json={"params": {}})["id"])


def _ask(who, sql: str) -> list:
    return who.ok("POST", "/sql/execute", json={"sql": sql, "engine": "duckdb"})["rows"]


def test_overdoses_have_the_estimate_and_the_change(users, health):
    assert _ask(
        users["analyst"],
        "SELECT d.title, f.deaths, f.change_pct FROM lakehouse.gld_health.fct_usa_overdose_month f "
        "JOIN lakehouse.gld_health.dim_drug d USING (drug) "
        "WHERE month_end = DATE '2026-07-31' AND drug IN ('any', 'synthetic_opioids') ORDER BY 1",
    ) == [["Any drug", 65693, -10.3], ["Synthetic opioids, mostly fentanyl", 33567, -18.3]]


def test_a_county_has_its_health_and_its_place(users, health):
    ((place, pct, latitude),) = _ask(
        users["analyst"],
        "SELECT d.place, f.pct, round(d.latitude) FROM lakehouse.gld_health.fct_county_measure f "
        "JOIN lakehouse.gld_health.dim_county d USING (county_code) "
        "WHERE f.measure = 'diabetes' ORDER BY f.pct DESC LIMIT 1",
    )
    assert place == "Oglala Lakota, South Dakota" and pct == 23.8 and latitude == 43


def test_a_second_run_loads_nothing_that_did_not_change(users, health):
    eng = users["engineer"]
    run = eng.assert_succeeded(eng.ok("POST", "/pipelines/health_medallion/runs", json={"params": {}})["id"])
    assert run["steps"][-1]["message"] == health["steps"][-1]["message"]


def test_the_ready_made_dashboard_shows_them(users, health, suffix):
    eng = users["engineer"]
    board = eng.ok("POST", "/dashboard-templates/us-health", json={"name": f"Health {suffix}"})
    results = eng.ok("POST", f"/dashboards/{board['id']}/refresh", json={})["results"]
    assert {r["status"] for r in results.values()} == {"ok"}, results
    assert all(r["rows"] for r in results.values())
