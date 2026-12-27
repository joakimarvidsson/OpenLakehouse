"""What Medicare and Medicaid spend, from Bronze to Gold (ADR-0175), on real rows of the editions of 2026."""

from __future__ import annotations

import pytest


@pytest.fixture(scope="module")
def medicare(users) -> dict:
    eng = users["engineer"]
    return eng.assert_succeeded(eng.ok("POST", "/pipelines/medicare_medallion/runs", json={"params": {}})["id"])


def _ask(who, sql: str) -> list:
    return who.ok("POST", "/sql/execute", json={"sql": sql, "engine": "duckdb"})["rows"]


def test_one_drug_in_three_programs(users, medicare):
    rows = _ask(
        users["analyst"],
        "SELECT f.program, f.spending_usd FROM lakehouse.gld_medicare.fct_drug_year f "
        "JOIN lakehouse.gld_medicare.dim_drug d USING (drug_id) WHERE d.drug = 'Keytruda' AND f.year = 2024 ORDER BY 1",
    )
    assert [r[0] for r in rows] == ["Medicaid", "Medicare Part B", "Medicare Part D"]
    assert 5.9e9 < float(rows[1][1]) < 6.1e9


def test_people_and_care_of_a_state(users, medicare):
    ((people, services),) = _ask(
        users["analyst"],
        "SELECT max(y.people), count(*) FROM lakehouse.gld_medicare.fct_state_year y "
        "JOIN lakehouse.gld_medicare.fct_state_service_year s USING (state_code, year) "
        "WHERE y.state_code = 'FL' AND y.year = 2024 AND y.age_group = 'All'",
    )
    assert int(people) == 5_358_416 and int(services) >= 15


def test_a_second_run_downloads_nothing(users, medicare):
    eng = users["engineer"]
    done = eng.assert_succeeded(eng.ok("POST", "/pipelines/medicare_medallion/runs", json={"params": {}})["id"])
    assert "the newest editions are loaded already" in str(done)


def test_the_ready_made_dashboard_shows_them(users, medicare, suffix):
    eng = users["engineer"]
    board = eng.ok("POST", "/dashboard-templates/medicare", json={"name": f"Medicare {suffix}"})
    results = eng.ok("POST", f"/dashboards/{board['id']}/refresh", json={})["results"]
    assert {r["status"] for r in results.values()} == {"ok"}, results
    ids = {w["title"]: w["id"] for w in board["widgets"]}
    assert results[ids["Newest full year"]]["rows"] == [["Year 2024"]]
    assert all(r["rows"] for r in results.values()), results
