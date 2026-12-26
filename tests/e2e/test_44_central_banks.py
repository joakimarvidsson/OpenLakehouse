"""Policy rates and inflation from Bronze to Gold (ADR-0137), on rows that were recorded from the BIS."""

from __future__ import annotations

import pytest


def sql(api, q: str) -> list[list]:
    return api.ok("POST", "/sql/execute", json={"sql": q, "engine": "duckdb"})["rows"]


@pytest.fixture(scope="module")
def rates(users) -> dict:
    eng = users["engineer"]
    return eng.assert_succeeded(eng.ok("POST", "/pipelines/central_banks_medallion/runs", json={"params": {}})["id"])


def test_a_decision_joins_to_its_country(users, rates):
    assert sql(
        users["analyst"],
        "SELECT c.country_name, c.central_bank, r.previous_rate_pct, r.rate_pct, r.direction "
        "FROM lakehouse.gld_central_banks.fct_rate_change r JOIN lakehouse.gld_central_banks.dim_country c "
        "USING (country_code) WHERE r.changed_on = DATE '2026-12-21' AND c.country_code = 'JPN'",
    ) == [["Japan", "Bank of Japan", 1.25, 1.5, "raise"]]


def test_house_prices_join_to_rates(users, rates):
    ((name, change, rate),) = sql(
        users["analyst"],
        "SELECT c.country_name, q.real_change_1y_pct, m.policy_rate_pct "
        "FROM lakehouse.gld_central_banks.fct_country_quarter q "
        "JOIN lakehouse.gld_central_banks.dim_country c USING (country_code) "
        "JOIN lakehouse.gld_central_banks.fct_country_month m ON m.country_code = q.country_code "
        "AND m.month = date_trunc('month', q.quarter_end) "
        "WHERE q.country_code = 'SWE' AND q.quarter_end = DATE '2026-09-30'",
    )
    assert name == "Sweden" and change is not None and rate is not None


def test_the_ready_made_dashboard_shows_them(users, rates, suffix):
    eng = users["engineer"]
    board = eng.ok("POST", "/dashboard-templates/central-banks", json={"name": f"Central banks {suffix}"})
    results = eng.ok("POST", f"/dashboards/{board['id']}/refresh", json={})["results"]
    assert {r["status"] for r in results.values()} == {"ok"}, results
    ids = {w["title"]: w["id"] for w in board["widgets"]}
    assert results[ids["Policy rate now (%)"]]["rows"] == [[4.125]]
    changes = results[ids["Central banks that raised or cut, by year"]]["rows"]
    assert [r[0] for r in changes] == sorted(r[0] for r in changes) and len(changes) > 8
