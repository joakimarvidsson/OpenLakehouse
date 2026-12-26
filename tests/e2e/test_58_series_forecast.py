"""What comes next in the rows of a query (ADR-0165), on rows of the Bank for International Settlements."""

from __future__ import annotations

import pytest

QUERY = (
    "SELECT month, inflation_pct FROM lakehouse.gld_central_banks.fct_country_month "
    "WHERE country_code = 'SWE' AND inflation_pct IS NOT NULL ORDER BY month"
)


@pytest.fixture(scope="module")
def inflation(users) -> dict:
    eng = users["engineer"]
    eng.assert_succeeded(eng.ok("POST", "/pipelines/central_banks_medallion/runs", json={"params": {}})["id"])
    return users["analyst"].ok("POST", "/sql/execute", json={"sql": QUERY, "engine": "duckdb"})


def test_the_rows_of_a_query_are_forecast(users, inflation):
    names = [c["name"] for c in inflation["columns"]]
    out = users["analyst"].ok("POST", "/sql/forecast", json={"columns": names, "rows": inflation["rows"], "periods": 3})
    assert out["period"] == "month" and len(out["forecast"]) == 3
    assert out["history"][-1][0] < out["forecast"][0]["date"]
    assert all(f["low"] <= f["value"] <= f["high"] for f in out["forecast"])


def test_a_viewer_may_not_and_text_is_refused(users, inflation):
    body = {"columns": ["a", "b"], "rows": [["x", 1.0]] * 12}
    assert users["viewer"].request("POST", "/sql/forecast", json=body).status_code == 403
    r = users["analyst"].request("POST", "/sql/forecast", json=body)
    assert r.status_code == 422 and "No forecast" in r.text
