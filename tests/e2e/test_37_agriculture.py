"""Farm goods from Bronze to Gold (ADR-0122), on a part of the USDA's own file that was recorded."""

from __future__ import annotations

import pytest

FACT = "lakehouse.gld_agriculture.fct_product_country_year"
JOINED = (
    f"{FACT} JOIN lakehouse.gld_agriculture.dim_country USING (country_code) "
    "JOIN lakehouse.gld_agriculture.dim_product USING (product_code)"
)


def sql(api, q: str) -> list[list]:
    return api.ok("POST", "/sql/execute", json={"sql": q, "engine": "duckdb"})["rows"]


@pytest.fixture(scope="module")
def agriculture(users) -> dict:
    eng = users["engineer"]
    run = eng.ok("POST", "/pipelines/agriculture_medallion/runs", json={"params": {"from_year": 2018}})
    return eng.assert_succeeded(run["id"])


def test_balances_join_to_a_country_and_a_product(users, agriculture):
    a = users["analyst"]
    assert sql(
        a,
        f"SELECT country_name, iso3, region, round(production_t / 1e6, 1) FROM {JOINED} "
        "WHERE product_name = 'Corn' AND market_year = 2024 ORDER BY 4 DESC LIMIT 2",
    ) == [["United States", "USA", "North America", 378.3], ["China", "CHN", "East Asia", 294.9]]
    assert sql(a, f"SELECT count(*) FROM {JOINED}") == sql(a, f"SELECT count(*) FROM {FACT}")


def test_the_ready_made_dashboard_shows_it(users, agriculture, suffix):
    eng = users["engineer"]
    board = eng.ok("POST", "/dashboard-templates/farm-goods", json={"name": f"Farm goods {suffix}"})
    results = eng.ok("POST", f"/dashboards/{board['id']}/refresh", json={})["results"]
    assert {r["status"] for r in results.values()} == {"ok"}, results
    ids = {w["title"]: w["id"] for w in board["widgets"]}
    assert len(results[ids["Countries (million tonnes)"]]["rows"]) == 8


def test_wrong_parameters_are_refused_before_a_run(users):
    wrong = {"params": {"from_year": 1900}}
    assert users["engineer"].post("/pipelines/agriculture_medallion/runs", json=wrong).status_code == 422
