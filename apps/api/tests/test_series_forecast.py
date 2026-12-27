"""What comes next in any series of dates and values (ADR-0165)."""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from openlakehouse import agent as assistant
from openlakehouse import evals
from openlakehouse import series_forecast as sf
from openlakehouse.routers import mcp
from openlakehouse.routers import sql as sql_routes
from openlakehouse.security import Principal, current_principal

P = Principal("a", "a", "analyst")
NORWAY = [float(v) for v in evals.Lake.INFLATION["NOR"].split()]


def months(values, start=(2023, 12), day=1):
    return [[sf.following(date(*start, day), "month", i, day > 27).isoformat(), v] for i, v in enumerate(values)]


def test_months_go_on_after_the_newest_one():
    out = sf.forecast(["month", "inflation_pct"], months(NORWAY), 3, date(2026, 12, 26))
    assert [r["when"] for r in out["forecast"]] == ["Dec 2026", "Jan 2027", "Feb 2027"]
    assert (out["date"], out["value"], out["period"]) == ("month", "inflation_pct", "month")
    assert all(r["low"] < r["value"] < r["high"] and 2.5 < r["value"] < 4 for r in out["forecast"])
    assert out["history"][-1] == ["2026-11-01", 3.3] and out["maybe_incomplete"] is None
    assert "The last known value is 3.3." in out["summary"] and "off by" in out["summary"]


def test_rows_may_come_in_any_order_and_with_holes():
    rows = months(NORWAY)
    rows[4][1] = None
    mixed = [[v, "NOR", d] for d, v in reversed(rows)]
    out = sf.forecast(["v", "code", "month"], mixed)
    assert out["forecast"][0]["date"] == "2026-12-01" and len(out["history"]) == 35 and len(out["forecast"]) == 6


@pytest.mark.parametrize(
    ("days", "period", "following"),
    [
        ([date(2026, 1, 1) + timedelta(days=i) for i in range(40)], "day", ["2026-02-10", "2026-02-11"]),
        ([date(2026, 12, 25) - timedelta(days=7 * i) for i in range(20)], "week", ["2027-01-01", "2027-01-08"]),
        ([date(2020, 1, 31), *(sf.following(date(2020, 1, 31), "month", i, True) for i in range(1, 25))], "month",
         ["2022-02-28", "2022-03-31"]),
        ([sf.following(date(2020, 3, 31), "quarter", i, True) for i in range(20)], "quarter",
         ["2025-03-31", "2025-06-30"]),
        (list(range(1990, 2026)), "year", ["2026-01-01", "2027-01-01"]),
        (["2024-Q1", "2024-Q2", "2024-Q3", "2024-Q4", "2025-Q1", "2025-Q2", "2025-Q3", "2025-Q4", "2026-Q1", "2026-Q2"],
         "quarter", ["2026-07-01", "2026-10-01"]),
    ],
)  # fmt: skip
def test_the_dates_say_how_often(days, period, following):
    out = sf.forecast(["d", "v"], [[str(d) if isinstance(d, date) else d, i % 3] for i, d in enumerate(days)], 2)
    assert out["period"] == period and [r["date"] for r in out["forecast"]] == following


def test_working_days_leave_out_the_weekend_and_repeat_after_five():
    days = [d for i in range(120) if (d := date(2026, 1, 1) + timedelta(days=i)).weekday() < 5]
    out = sf.forecast(["d", "v"], [[d.isoformat(), 10 * d.weekday()] for d in days], 6)
    assert out["period"] == "working day" and out["method"] == "the same day of the week before"
    assert all(date.fromisoformat(r["date"]).weekday() < 5 for r in out["forecast"])
    assert all(r["value"] == 10 * date.fromisoformat(r["date"]).weekday() for r in out["forecast"])


def test_a_month_that_is_not_over_is_pointed_out():
    out = sf.forecast(["m", "v"], months([5.0] * 37), 1, date(2026, 12, 26))
    assert out["maybe_incomplete"] == "Dec 2026" and "Dec 2026 is not over yet" in out["summary"]


@pytest.mark.parametrize(
    ("columns", "rows", "message"),
    [
        (["m", "v"], [], "gives no rows"),
        (["name", "v"], [["a", 1], ["b", 2]], "no column holds dates"),
        (["m", "name"], [["2026-01-01", "a"]], "no column holds numbers"),
        (["m", "v"], months([1, 2, 3]), "3 values, and a forecast needs 10"),
        (["m", "v"], months(NORWAY) + months(NORWAY), "several values for 2023-12-01.*GROUP BY m"),
        (["m", "v"], [[f"{y}-01-01", 1] for y in range(1950, 2020, 5)], "days between the values"),
    ],
)
def test_what_does_not_work_is_explained(columns, rows, message):
    with pytest.raises(sf.SeriesError, match=message):
        sf.forecast(columns, rows)


def test_a_forecast_is_not_longer_than_half_the_past():
    with pytest.raises(sf.SeriesError, match="at most 18"):
        sf.forecast(["m", "v"], months(NORWAY), 19)


def test_the_tool_runs_the_query_as_the_user(monkeypatch):
    asked = []

    def run(p, a):
        asked.append((p, a))
        return {"columns": [{"name": "month"}, {"name": "v"}], "rows": months(NORWAY), "truncated": False}

    monkeypatch.setattr(mcp, "_run_sql", run)
    res = mcp.call_tool(P, {"name": "forecast_series", "arguments": {"sql": "SELECT 1", "periods": 2}})
    out = res["structuredContent"]
    assert not res.get("isError") and len(out["forecast"]) == 2 and len(out["history"]) == 5
    assert asked == [(P, {"sql": "SELECT 1", "limit": sf.MAX_POINTS})]
    monkeypatch.setattr(mcp, "_run_sql", lambda p, a: run(p, a) | {"truncated": True})
    res = mcp.call_tool(P, {"name": "forecast_series", "arguments": {"sql": "SELECT 1"}})
    assert res["isError"] and "Select one series" in res["content"][0]["text"]


def test_the_assistant_gets_it_for_questions_about_what_comes_next(control_db):
    def offered(text):
        return "forecast_series" in {t["function"]["name"] for t in assistant.tool_specs(P, text)}

    assert offered("What will the inflation of Sweden be in six months?") and offered("Forecast the oil price")
    assert not offered("What was the inflation of Sweden in 2025?")
    system = assistant._system(P, assistant.tool_specs(P, "Forecast the oil price"))
    assert "call forecast_series once" in system
    assert "forecast_series" in assistant.ROW_TOOLS  # its result holds values of tables


def test_the_api_forecasts_rows_that_the_caller_has():
    app = FastAPI()
    app.include_router(sql_routes.router)

    def post(role, **change):
        app.dependency_overrides[current_principal] = lambda: Principal("a", "a", role)
        body = {"columns": ["month", "v"], "rows": months(NORWAY), "periods": 2} | change
        return TestClient(app).post("/sql/forecast", json=body)

    r = post("analyst")
    assert r.status_code == 200 and [f["when"] for f in r.json()["forecast"]] == ["Dec 2026", "Jan 2027"]
    r = post("analyst", rows=[["a", "b"]])
    assert r.status_code == 422 and "no column holds dates" in r.text
    assert post("analyst", rows=[["a"]]).status_code == 422
    assert post("viewer").status_code == 403
