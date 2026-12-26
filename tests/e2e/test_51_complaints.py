"""Complaints about banks and lenders from Bronze to Gold (ADR-0156), on answers recorded from the CFPB."""

from __future__ import annotations

import pytest

PARAMS = {"years": 2, "end_year": 2025}


def sql(api, q: str) -> list[list]:
    return api.ok("POST", "/sql/execute", json={"sql": q, "engine": "duckdb"})["rows"]


@pytest.fixture(scope="module")
def complaints(users) -> dict:
    eng = users["engineer"]
    return eng.assert_succeeded(eng.ok("POST", "/pipelines/complaints_medallion/runs", json={"params": PARAMS})["id"])


def test_complaints_join_to_their_product_and_state(users, complaints):
    a = users["analyst"]
    top = sql(
        a,
        "SELECT f.company FROM lakehouse.gld_complaints.fct_company_quarter f "
        "JOIN lakehouse.gld_complaints.dim_product p USING (product_key) WHERE p.product = 'Credit reporting' "
        "GROUP BY 1 ORDER BY sum(f.complaints) DESC LIMIT 3",
    )
    assert {c[:7].upper() for (c,) in top} == {"EQUIFAX", "EXPERIA", "TRANSUN"}
    ((states, lost),) = sql(
        a,
        "SELECT count(DISTINCT d.state), count(*) FILTER (d.state IS NULL) "
        "FROM lakehouse.gld_complaints.fct_state_quarter f "
        "LEFT JOIN lakehouse.gld_complaints.dim_state d USING (state_code)",
    )
    assert states >= 51 and lost == 0


def test_the_ready_made_dashboard_shows_them(users, complaints, suffix):
    eng = users["engineer"]
    board = eng.ok("POST", "/dashboard-templates/complaints", json={"name": f"Complaints {suffix}"})
    results = eng.ok("POST", f"/dashboards/{board['id']}/refresh", json={})["results"]
    assert {r["status"] for r in results.values()} == {"ok"}, results
    assert all(r["rows"] for r in results.values()), results
    ids = {w["title"]: w["id"] for w in board["widgets"]}
    assert results[ids["Newest quarter ends"]]["rows"] == [["31 Dec 2025"]]


def test_wrong_parameters_are_refused_before_a_run(users):
    for bad in ({"years": 0}, {"end_year": 2011}):
        assert users["engineer"].post("/pipelines/complaints_medallion/runs", json={"params": bad}).status_code == 422
