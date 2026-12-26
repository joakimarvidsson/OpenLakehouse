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


def test_the_ready_made_dashboard_shows_them(users, rates, suffix):
    eng = users["engineer"]
    board = eng.ok("POST", "/dashboard-templates/central-banks", json={"name": f"Central banks {suffix}"})
    results = eng.ok("POST", f"/dashboards/{board['id']}/refresh", json={})["results"]
    assert {r["status"] for r in results.values()} == {"ok"}, results
    ids = {w["title"]: w["id"] for w in board["widgets"]}
    assert results[ids["Policy rate now (%)"]]["rows"] == [[4.125]]
    changes = results[ids["Central banks that raised or cut, by year"]]["rows"]
    assert [r[0] for r in changes] == sorted(r[0] for r in changes) and len(changes) > 8
