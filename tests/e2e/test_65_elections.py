"""Money in US election campaigns, from Bronze to Gold (ADR-0176), on real rows of the cycles 2022, 2024 and 2026."""

from __future__ import annotations

import pytest

PARAMS = {"params": {"first_cycle": 2022}}


@pytest.fixture(scope="module")
def elections(users) -> dict:
    eng = users["engineer"]
    return eng.assert_succeeded(eng.ok("POST", "/pipelines/elections_medallion/runs", json=PARAMS)["id"])


def _ask(who, sql: str) -> list:
    return who.ok("POST", "/sql/execute", json={"sql": sql, "engine": "duckdb"})["rows"]


def test_one_campaign_with_two_names_counts_once(users, elections):
    rows = _ask(
        users["analyst"],
        "SELECT candidate, receipts_usd, is_main FROM lakehouse.gld_elections.fct_candidate_cycle "
        "WHERE candidate_id IN ('P80000722', 'P00009423') AND cycle = 2024 ORDER BY candidate",
    )
    assert [(r[0], r[2]) for r in rows] == [("BIDEN, JOSEPH R JR", False), ("HARRIS, KAMALA", True)]
    assert float(rows[0][1]) == float(rows[1][1]) > 1.1e9


def test_who_paid_against_whom(users, elections):
    ((committee, kind, usd),) = _ask(
        users["analyst"],
        "SELECT p.committee, p.kind, s.amount_usd FROM lakehouse.gld_elections.fct_support_cycle s "
        "JOIN lakehouse.gld_elections.dim_committee p USING (committee_id) "
        "JOIN lakehouse.gld_elections.dim_candidate c USING (candidate_id) "
        "WHERE c.candidate LIKE 'MORENO, BERN%' AND s.kind = 'spent against' AND s.cycle = 2024 "
        "ORDER BY s.amount_usd DESC LIMIT 1",
    )
    assert (committee, kind) == ("WINSENATE", "super PAC") and float(usd) > 5e7


def test_made_up_filings_do_not_count(users, elections):
    ((made_up, counted),) = _ask(
        users["analyst"],
        "SELECT max(receipts_usd) FILTER (is_made_up), max(receipts_usd) FILTER (is_main) "
        "FROM lakehouse.gld_elections.fct_candidate_cycle WHERE cycle = 2022",
    )
    assert float(made_up) == 384e6 and float(counted) < 3e8


def test_a_second_run_downloads_nothing(users, elections):
    eng = users["engineer"]
    done = eng.assert_succeeded(eng.ok("POST", "/pipelines/elections_medallion/runs", json=PARAMS)["id"])
    assert "no file has changed" in str(done)


def test_a_wrong_first_cycle_is_refused_at_once(users):
    r = users["engineer"].c.post("/pipelines/elections_medallion/runs", json={"params": {"first_cycle": 2009}})
    assert r.status_code in (400, 422) and "even year" in r.text


def test_the_ready_made_dashboard_shows_them(users, elections, suffix):
    eng = users["engineer"]
    board = eng.ok("POST", "/dashboard-templates/elections", json={"name": f"Elections {suffix}"})
    results = eng.ok("POST", f"/dashboards/{board['id']}/refresh", json={})["results"]
    assert {r["status"] for r in results.values()} == {"ok"}, results
    ids = {w["title"]: w["id"] for w in board["widgets"]}
    assert results[ids["Newest finished cycle"]]["rows"] == [["Year 2026"]]
    assert all(r["rows"] for r in results.values()), results
