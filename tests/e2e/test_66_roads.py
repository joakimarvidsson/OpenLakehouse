"""US road deaths and vehicle recalls, from Bronze to Gold (ADR-0181), on real rows of four small states."""

from __future__ import annotations

import pytest

PARAMS = {"params": {"first_year": 2021}}


@pytest.fixture(scope="module")
def roads(users) -> dict:
    eng = users["engineer"]
    return eng.assert_succeeded(eng.ok("POST", "/pipelines/roads_medallion/runs", json=PARAMS)["id"])


def _ask(who, sql: str) -> list:
    return who.ok("POST", "/sql/execute", json={"sql": sql, "engine": "duckdb"})["rows"]


def test_every_death_is_there_once(users, roads):
    ((years, deaths, people, states),) = _ask(
        users["analyst"],
        "SELECT (SELECT count(*) FROM lakehouse.gld_roads.fct_year), "
        "(SELECT sum(deaths) FROM lakehouse.gld_roads.fct_crash), "
        "(SELECT sum(deaths) FROM lakehouse.gld_roads.fct_deaths_year), "
        "(SELECT count(DISTINCT state_code) FROM lakehouse.gld_roads.fct_state_year)",
    )
    assert (years, states) == (4, 4) and int(deaths) == int(people) > 1000


def test_which_models_were_recalled(users, roads):
    rows = _ask(
        users["analyst"],
        "SELECT DISTINCT m.model, r.units FROM lakehouse.gld_roads.fct_recalled_model m "
        "JOIN lakehouse.gld_roads.fct_recall r USING (recall_id) WHERE recall_id = '24V935000' ORDER BY 1",
    )
    assert {r[1] for r in rows} == {696281} and "MODEL 3" in {r[0] for r in rows}


def test_a_second_run_loads_the_same(users, roads):
    eng = users["engineer"]
    before = _ask(users["analyst"], "SELECT * FROM lakehouse.gld_roads.fct_year ORDER BY 1")
    eng.assert_succeeded(eng.ok("POST", "/pipelines/roads_medallion/runs", json=PARAMS)["id"])
    assert _ask(users["analyst"], "SELECT * FROM lakehouse.gld_roads.fct_year ORDER BY 1") == before


def test_a_wrong_first_year_is_refused_at_once(users):
    r = users["engineer"].c.post("/pipelines/roads_medallion/runs", json={"params": {"first_year": 1960}})
    assert r.status_code in (400, 422) and "first_year" in r.text


def test_the_ready_made_dashboard_shows_them(users, roads, suffix):
    eng = users["engineer"]
    board = eng.ok("POST", "/dashboard-templates/road-safety", json={"name": f"Roads {suffix}"})
    results = eng.ok("POST", f"/dashboards/{board['id']}/refresh", json={})["results"]
    assert {r["status"] for r in results.values()} == {"ok"}, results
    ids = {w["title"]: w["id"] for w in board["widgets"]}
    assert results[ids["Killed on US roads"]]["rows"][0][0].endswith(" in 2024")
    assert all(r["rows"] for r in results.values()), results
