"""Banks of the United States from Bronze to Gold (ADR-0140), on rows that were recorded from the FDIC."""

from __future__ import annotations

import pytest


def sql(api, q: str) -> list[list]:
    return api.ok("POST", "/sql/execute", json={"sql": q, "engine": "duckdb"})["rows"]


@pytest.fixture(scope="module")
def banks(users) -> dict:
    eng = users["engineer"]
    return eng.assert_succeeded(eng.ok("POST", "/pipelines/us_banks_medallion/runs", json={"params": {}})["id"])


def test_a_failure_joins_to_its_bank_and_state(users, banks):
    assert sql(
        users["analyst"],
        "SELECT b.city, s.state_name, f.how_resolved, q.uninsured_pct, q.hidden_loss_pct_of_equity "
        "FROM lakehouse.gld_us_banks.fct_bank_failure f JOIN lakehouse.gld_us_banks.dim_bank b USING (bank_id) "
        "JOIN lakehouse.gld_us_banks.dim_state s ON s.state_code = b.state_code "
        "JOIN lakehouse.gld_us_banks.fct_bank_quarter q ON q.bank_id = b.bank_id AND q.quarter_end = b.last_quarter "
        "WHERE f.bank_name = 'SILICON VALLEY BANK'",
    ) == [["Santa Clara", "California", "Sold with all deposits", 93.877, 98.078]]


def test_the_ready_made_dashboard_shows_them(users, banks, suffix):
    eng = users["engineer"]
    board = eng.ok("POST", "/dashboard-templates/us-banks", json={"name": f"Banks {suffix}"})
    results = eng.ok("POST", f"/dashboards/{board['id']}/refresh", json={})["results"]
    assert {r["status"] for r in results.values()} == {"ok"}, results
    ids = {w["title"]: w["id"] for w in board["widgets"]}
    years = results[ids["Bank failures by year"]]["rows"]
    assert years[0][0] == 1934 and dict(map(tuple, years))[2023] == 5
    assert len(results[ids["Deposits of the chosen bank (billion dollars)"]]["rows"]) > 25
