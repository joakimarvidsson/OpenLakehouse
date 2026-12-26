"""Crypto futures from Bronze to Gold (ADR-0118), on a few answers that were written by hand in the exchange's
format."""

from __future__ import annotations

import pytest

PARAMS = {"top": 2, "days": 3, "end_date": "2026-01-03"}
FACT, DIM = "lakehouse.gld_crypto.fct_coin_day", "lakehouse.gld_crypto.dim_coin"


def sql(api, q: str) -> list[list]:
    return api.ok("POST", "/sql/execute", json={"sql": q, "engine": "duckdb"})["rows"]


@pytest.fixture(scope="module")
def crypto(users) -> dict:
    eng = users["engineer"]
    return eng.assert_succeeded(eng.ok("POST", "/pipelines/crypto_medallion/runs", json={"params": PARAMS})["id"])


def test_days_join_to_a_coin(users, crypto):
    a = users["analyst"]
    joined = f"{FACT} JOIN {DIM} USING (coin)"
    assert sql(a, f"SELECT coin, units, count(*), max(close) FROM {joined} GROUP BY 1, 2 ORDER BY 1") == [
        ["BTC", 1, 3, 120.0],
        ["kPEPE", 1000, 2, 0.02],
    ]
    assert sql(a, "SELECT DISTINCT reason FROM lakehouse.slv_crypto.rejects") == [["no trades"]]


def test_open_interest_and_other_exchanges(users, crypto):
    """ADR-0152."""
    a = users["analyst"]
    joined = f"lakehouse.gld_crypto.fct_coin_snapshot JOIN {DIM} USING (coin)"
    assert sql(a, f"SELECT coin, round(open_interest_usd, 2) FROM {joined} WHERE is_listed ORDER BY 1") == [
        ["BTC", 4500.0],
        ["ETH", 2000.0],
        ["kPEPE", 70.0],
    ]
    assert sql(
        a,
        "SELECT venue, round(funding_rate_yearly, 4) FROM lakehouse.gld_crypto.fct_venue_funding "
        "WHERE coin = 'BTC' ORDER BY 1",
    ) == [["Binance", 0.438], ["Bybit", -0.438], ["Hyperliquid", 0.876]]


def test_the_ready_made_dashboard_shows_it(users, crypto, suffix):
    eng = users["engineer"]
    board = eng.ok("POST", "/dashboard-templates/crypto-overview", json={"name": f"Crypto {suffix}"})
    results = eng.ok("POST", f"/dashboards/{board['id']}/refresh", json={})["results"]
    assert {r["status"] for r in results.values()} == {"ok"}, results
    ids = {w["title"]: w["id"] for w in board["widgets"]}
    assert results[ids["Coins"]]["rows"] == [[2]] and results[ids["Newest day"]]["rows"] == [["2026-01-03"]]
    assert results[ids["Open interest (million USD)"]]["rows"][0][0] == "BTC"
    assert len(results[ids["Funding for a year by exchange (%)"]]["rows"]) == 4


def test_wrong_parameters_are_refused_before_a_run(users):
    for bad in ({"top": 0}, {"days": 0}, {"end_date": "2999-01-01"}):
        assert users["engineer"].post("/pipelines/crypto_medallion/runs", json={"params": bad}).status_code == 422
