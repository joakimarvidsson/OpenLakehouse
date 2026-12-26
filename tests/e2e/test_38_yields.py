"""Interest rates from Bronze to Gold (ADR-0123), on the US Treasury's own files that were recorded."""

from __future__ import annotations

import pytest

CURVE = "lakehouse.gld_yields.fct_curve_day"


def sql(api, q: str) -> list[list]:
    return api.ok("POST", "/sql/execute", json={"sql": q, "engine": "duckdb"})["rows"]


@pytest.fixture(scope="module")
def yields(users) -> dict:
    eng = users["engineer"]
    run = eng.ok("POST", "/pipelines/yields_medallion/runs", json={"params": {"from_year": 2024}})
    return eng.assert_succeeded(run["id"])


def test_rates_join_to_their_maturity_and_give_the_curve(users, yields):
    a = users["analyst"]
    assert sql(
        a,
        "SELECT maturity, rate_pct FROM lakehouse.gld_yields.fct_rate_day "
        "JOIN lakehouse.gld_yields.dim_maturity USING (maturity_key) "
        "WHERE rate_date = DATE '2024-07-01' AND maturity_key IN ('nominal_2y', 'nominal_10y') ORDER BY months",
    ) == [["2 years", 4.77], ["10 years", 4.48]]
    assert sql(a, f"SELECT is_inverted, spread_10y_2y_bp FROM {CURVE} WHERE rate_date = DATE '2024-07-01'") == [
        [True, -29.0]
    ]


def test_the_ready_made_dashboard_shows_them(users, yields, suffix):
    eng = users["engineer"]
    board = eng.ok("POST", "/dashboard-templates/interest-rates", json={"name": f"Interest rates {suffix}"})
    results = eng.ok("POST", f"/dashboards/{board['id']}/refresh", json={})["results"]
    assert {r["status"] for r in results.values()} == {"ok"}, results
    ids = {w["title"]: w["id"] for w in board["widgets"]}
    assert len(results[ids["The curve now and a year ago (% a year)"]]["rows"]) == 14


def test_wrong_parameters_are_refused_before_a_run(users):
    wrong = {"params": {"from_year": 1900}}
    assert users["engineer"].post("/pipelines/yields_medallion/runs", json=wrong).status_code == 422
