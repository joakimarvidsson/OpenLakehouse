"""AI models, chips and data centers (ADR-0194): Bronze to Gold on recorded rows of Epoch AI."""

from __future__ import annotations

import pytest


@pytest.fixture(scope="module")
def ai_models(users) -> dict:
    eng = users["engineer"]
    return eng.assert_succeeded(eng.ok("POST", "/pipelines/ai_models_medallion/runs", json={"params": {}})["id"])


def _ask(who, sql: str) -> list:
    return who.ok("POST", "/sql/execute", json={"sql": sql, "engine": "duckdb"})["rows"]


def test_the_best_open_model_and_how_far_it_is_behind(users, ai_models):
    ((model, organization, months),) = _ask(
        users["analyst"],
        "SELECT f.model, m.organization, f.months_behind_closed FROM lakehouse.gld_ai.fct_frontier_month f "
        "JOIN lakehouse.gld_ai.dim_model m USING (model) WHERE f.access = 'open' AND f.month = DATE '2026-11-01'",
    )
    assert (model, organization) == ("Kimi K3.1 Pro", "Moonshot") and 5 < months < 10


def test_a_data_center_has_its_place_and_its_history(users, ai_models):
    ((owner, state, steps),) = _ask(
        users["analyst"],
        "SELECT d.owner, d.state_code, count(*) FROM lakehouse.gld_ai.dim_data_center d "
        "JOIN lakehouse.gld_ai.fct_data_center_step s USING (data_center) WHERE d.data_center = 'Colossus 2' "
        "GROUP BY 1, 2",
    )
    assert (owner, state) == ("SpaceXAI", "TN") and steps > 5


def test_the_source_is_credited_and_nobody_is_named(users, ai_models):
    table = users["analyst"].ok("GET", "/catalog/tables/gld_ai/dim_model")
    assert "Epoch AI" in str(table) and "CC BY 4.0" in str(table)
    assert _ask(
        users["engineer"], "SELECT count(*) FROM lakehouse.brz_ai.rows_raw WHERE record LIKE '%\"Authors\"%'"
    ) == [[0]]


def test_the_ready_made_dashboard_shows_them(users, ai_models, suffix):
    eng = users["engineer"]
    board = eng.ok("POST", "/dashboard-templates/ai-models", json={"name": f"AI {suffix}"})
    results = eng.ok("POST", f"/dashboards/{board['id']}/refresh", json={})["results"]
    assert {r["status"] for r in results.values()} == {"ok"}, results
    assert all(r["rows"] for r in results.values())
