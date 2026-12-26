"""What a metric will probably be next, with a range from how wrong such forecasts were (ADR-0109)."""

from __future__ import annotations

import math
import random
from datetime import date, timedelta

import pytest
from openlakehouse import metric_defs as md
from openlakehouse import metric_forecast as mf
from openlakehouse.security import Principal
from test_metric_defs import REVENUE, _post, agent, lake  # noqa: F401 - orders of January and February 2026

P = Principal("a", "a", "analyst")
TODAY = date(2026, 12, 26)  # a Saturday


def _forecast(values, period="day", *, late=0, expression="SUM(amount)", **q):
    """A forecast from these values, the last one ``late`` periods before the last complete one. None is no row."""
    m = md.MetricIn(**{**REVENUE, "expression": expression})
    day = mf._before(mf.start_of(TODAY, period), period, len(values) + late)
    rows = []
    for v in values:
        if v is not None:
            rows.append([f"{day} 00:00:00", v])
        day = mf.next_start(day, period)
    asked = []

    def query(_p, _name, given):
        asked.append(given)
        return {"metric": m.name, "rows": rows}

    return mf.forecast(P, m, mf.ForecastQuery(period=period, **q), TODAY, query), asked[0]


def test_a_week_repeats_itself():
    values = [200 if (TODAY - timedelta(days=60 - i)).weekday() < 5 else 60 for i in range(60)]
    out, asked = _forecast(values, periods=4)
    assert [(r["since"], r["value"]) for r in out["forecast"]] == [
        ("2026-12-26", 60),
        ("2026-12-27", 60),
        ("2026-12-28", 200),
        ("2026-12-29", 200),
    ]
    assert out["method"] == "the same day of the week before" and out["off_by_pct"] == 0 and out["total"] == 520
    assert [r["current"] for r in out["forecast"]] == [True, False, False, False] and not out["late"]
    assert (asked.grain, asked.since, asked.until, asked.limit) == ("day", "2026-06-27", "2026-12-26", 200)
    assert len(out["history"]) == 60
    lines = out["summary"].splitlines()
    assert lines[1] == "2026-12-26 (the current day, all of it): 60 EUR, range 60 to 60."
    assert "Together: 520 EUR." in lines and lines[-1].startswith("Method: the same day of the week before.")


def test_a_season_on_top_of_growth_is_followed():
    def value(i):
        return 100 + 2 * i + (30 if i % 12 == 11 else 0)

    out, _ = _forecast([value(i) for i in range(48)], "month")
    assert out["method"] == "the trend and the month of the year" and len(out["forecast"]) == 3
    assert out["forecast"][0]["value"] == pytest.approx(value(48), rel=0.03)


def test_the_simplest_method_wins_a_tie_and_the_range_gets_wider():
    rng = random.Random(3)  # noqa: S311 - not for security
    walk = [100.0]
    for _ in range(120):
        walk.append(walk[-1] + rng.gauss(0, 3))
    out, _ = _forecast(walk, periods=10)
    assert out["method"] == "the last value"
    widths = [r["high"] - r["low"] for r in out["forecast"]]
    assert widths == sorted(widths) and widths[-1] > widths[0]


@pytest.mark.parametrize("size", [16, 70])
def test_the_range_holds_about_nine_of_ten(size):
    rng = random.Random(size)  # noqa: S311 - not for security
    held = []
    for _ in range(80):
        v = [100 + rng.gauss(0, 5) for _ in range(size)]
        made = mf.predict(v[:-3], 3, "day")["values"]
        held += [low <= x <= high for (_, low, high), x in zip(made, v[-3:], strict=True)]
    assert sum(held) / len(held) > 0.8


def test_days_without_rows_are_zero_for_a_sum_and_the_last_value_for_an_average():
    values = [10, None] * 10 + [10]
    assert [v for _, v in _forecast(values)[0]["history"][:3]] == [10, 0, 10]
    average, _ = _forecast(values, expression="AVG(amount)")
    assert {v for _, v in average["history"]} == {10} and average["total"] is None
    assert all(r["low"] >= 0 for r in _forecast(values)[0]["forecast"])


def test_it_starts_after_the_newest_data():
    out, _ = _forecast([5] * 20, late=3, periods=2)
    assert out["late"] and [r["since"] for r in out["forecast"]] == ["2026-12-23", "2026-12-24"]
    assert "There is no newer data than that" in out["summary"]


def test_it_says_when_there_is_too_little():
    with pytest.raises(md.MetricError, match="values for 9 complete months, and a forecast needs 10. Try weeks"):
        _forecast([1] * 9, "month")
    with pytest.raises(md.MetricError, match="values for 0 complete days"):
        _forecast([])
    with pytest.raises(md.MetricError, match="With 12 days of history, forecast at most 6"):
        _forecast([1] * 12, periods=7)
    assert len(_forecast([1] * 10)[0]["forecast"]) == 5
    with pytest.raises(md.MetricError, match="no time column"):
        mf.forecast(P, md.MetricIn(**{**REVENUE, "time_column": None}), mf.ForecastQuery(), TODAY)


@pytest.mark.parametrize("period", ["day", "week", "month", "quarter"])
def test_every_length_and_period_gives_numbers(period):
    for n in range(mf.ENOUGH, 45):
        for h in {1, n // 2}:
            values = mf.predict([math.sin(i) * 50 for i in range(n)], h, period)["values"]
            assert len(values) == h and all(math.isfinite(x) for row in values for x in row)


def test_people_apps_and_the_assistant_can_ask_for_it(lake, monkeypatch):  # noqa: F811
    from openlakehouse import agent as assistant
    from openlakehouse.routers import mcp

    assert _post(lake, **REVENUE).status_code == 201
    url = "/metric-definitions/revenue/forecast"
    assert lake["req"]("POST", url, "viewer", json={}).status_code == 403
    assert lake["req"]("POST", "/metric-definitions/nope/forecast", "analyst", json={}).status_code == 404
    assert lake["req"]("POST", url, "analyst", json={"period": "year"}).status_code == 422
    few = lake["req"]("POST", url, "analyst", json={"period": "quarter"})
    assert few.status_code == 400 and "a forecast needs 10" in few.json()["detail"]

    class Clock(mcp.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 3, 1, 6, tzinfo=tz)

    monkeypatch.setattr(mcp, "datetime", Clock)
    body = {"period": "day", "periods": 2}
    made = lake["req"]("POST", url, "analyst", json=body).json()
    assert len(made["forecast"]) == 2 and len(made["history"]) > 10
    res = mcp.call_tool(P, {"name": "forecast_metric", "arguments": {"metric": "revenue", **body}})
    assert not res["isError"] and res["structuredContent"]["forecast"] == made["forecast"]
    assert len(res["structuredContent"]["history"]) == 5
    with pytest.raises(LookupError, match="periods is out of range"):
        mcp.call_tool(
            P, {"name": "forecast_metric", "arguments": {"metric": "revenue", "period": "day", "periods": 99}}
        )

    def offered(text):
        return "forecast_metric" in {t["function"]["name"] for t in assistant.tool_specs(P, text)}

    assert offered("What will revenue be next month?") and not offered("What was the revenue per country?")
    assert "call forecast_metric once" in assistant._system(P, assistant.tool_specs(P, "Forecast the revenue"))
