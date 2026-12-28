"""What is in food (ADR-0250): Bronze to Gold on 670 recorded foods of FoodData Central."""

from __future__ import annotations

import pytest


@pytest.fixture(scope="module")
def foods(users) -> dict:
    eng = users["engineer"]
    return eng.assert_succeeded(eng.ok("POST", "/pipelines/foods_medallion/runs", json={"params": {}})["id"])


def test_what_a_food_has_in_a_portion(users, foods):
    sql = (
        "SELECT a.amount_per_100g, n.unit, a.portion, n.daily_value FROM lakehouse.gld_foods.fct_food_nutrient a "
        "JOIN lakehouse.gld_foods.dim_nutrient n USING (nutrient_id) WHERE a.food = 'Broccoli, raw' "
        "AND a.food_source = 'Standard reference' AND n.nutrient = 'Vitamin C'"
    )
    rows = users["analyst"].ok("POST", "/sql/execute", json={"sql": sql, "engine": "duckdb"})["rows"]
    assert rows == [[89.2, "mg", "1 cup chopped", 90.0]]


def test_archives_that_are_here_are_not_read_again(users, foods):
    eng = users["engineer"]
    again = eng.assert_succeeded(eng.ok("POST", "/pipelines/foods_medallion/runs", json={"params": {}})["id"])
    ingest = next(s for s in again["steps"] if s["name"] == "ingest")
    assert ingest["rows_out"] == 0


def test_the_ready_made_dashboard_shows_it(users, foods, suffix):
    eng = users["engineer"]
    board = eng.ok("POST", "/dashboard-templates/foods", json={"name": f"Foods {suffix}"})
    results = eng.ok("POST", f"/dashboards/{board['id']}/refresh", json={})["results"]
    assert {r["status"] for r in results.values()} == {"ok"}, results
    assert all(r["rows"] for r in results.values())
