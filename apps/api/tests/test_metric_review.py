"""How all metrics are doing, the unusual ones first (ADR-0108)."""

from __future__ import annotations

from datetime import date

import pytest
from openlakehouse import metric_defs as md
from openlakehouse import metric_review as mr
from openlakehouse.security import Principal
from test_metric_defs import REVENUE, _post, agent, lake  # noqa: F401 - orders of January and February 2026

P = Principal("a", "a", "analyst")
TODAY = date(2026, 12, 26)


def _metrics(*names, **extra):
    return [md.MetricIn(**{**REVENUE, "name": n, "unit": "", **extra}) for n in names]


def _months(*values):
    """A query that answers with these values for the months up to November 2026, the latest last."""
    first = 12 - len(values)
    return [[f"2026-{first + i:02d}-01 00:00:00", v] for i, v in enumerate(values)]


def _review(rows, metrics=None, period="month"):
    asked = []

    def query(_p, name, q):
        asked.append((name, q.grain, q.since, q.until))
        if isinstance(rows[name], Exception):
            raise rows[name]
        return {"metric": name, "rows": rows[name]}

    return mr.review(P, metrics or _metrics(*rows), period, TODAY, query), asked


def test_unusual_metrics_come_first_and_a_broken_one_stops_no_other():
    out, asked = _review(
        {
            "broken": ValueError("Table gld_sales.gone not found\nmore"),
            "calm": _months(50, 52, 49, 51, 50, 48, 50),
            "new": _months(5, 8),
            "wild": _months(100, 104, 98, 101, 99, 102, 60),
        }
    )
    assert [m["metric"] for m in out["metrics"]] == ["wild", "calm", "new", "broken"]
    wild, calm, new, broken = out["metrics"]
    assert (wild["value"], wild["before"], wild["change_pct"], wild["unusual"]) == (60, 102, -41.2, True)
    assert not calm["unusual"] and calm["usual"]["periods"] == 6
    assert (new["change_pct"], new["usual"], new["unusual"]) == (60, None, False)
    assert broken["error"] == "Table gld_sales.gone not found"
    assert (out["since"], out["until"], out["before"]) == ("2026-11-01", "2026-12-01", "2026-10-01")
    assert asked[1] == ("calm", "month", "2025-11-01", "2026-12-01")
    lines = out["summary"].splitlines()
    assert lines[0] == "3 metrics for the last complete month (2026-11-01 to 2026-11-30). Unusual: 1."
    assert lines[1].startswith("wild: 60, -41.2% from 102 the month before. UNUSUAL: usually ")
    assert "new: 8, +60% from 5 the month before. Too little history" in lines[3]
    assert lines[4] == "broken could not be read: Table gld_sales.gone not found"


def test_a_day_is_compared_with_the_same_day_of_the_week_before():
    out, _ = _review({"daily": [["2026-12-18", 10], ["2026-12-24", 90], ["2026-12-25", 20]]}, period="day")
    (daily,) = out["metrics"]
    assert (daily["value"], daily["before"], daily["change_pct"]) == (20, 10, 100)
    assert "(2026-12-25)" in out["summary"] and "from 10 the same day of the week before" in out["summary"]


def test_metrics_without_time_are_named_and_there_is_a_limit():
    many = _metrics(*(f"m{i}" for i in range(mr.MAX_METRICS + 2)))
    out, asked = _review({m.name: [] for m in many}, [*many, *_metrics("total", time_column=None)])
    assert len(asked) == mr.MAX_METRICS and out["left_out"] == 2 and out["without_time"] == ["total"]
    assert out["metrics"][0]["value"] is None and not out["metrics"][0]["unusual"]


def test_people_and_the_assistant_can_ask_for_it(lake, monkeypatch):  # noqa: F811
    from openlakehouse import agent as assistant
    from openlakehouse.routers import mcp

    class Clock(mcp.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 3, 1, 6, tzinfo=tz)

    monkeypatch.setattr(mcp, "datetime", Clock)
    assert _post(lake, **REVENUE).status_code == 201
    url = "/metric-definitions/review"
    assert lake["req"]("GET", url, "viewer").status_code == 403
    assert lake["req"]("GET", url, "analyst", params={"period": "year"}).status_code == 422
    (revenue,) = lake["req"]("GET", url, "analyst", params={"period": "month"}).json()["metrics"]
    assert (revenue["value"], revenue["before"], revenue["change_pct"], revenue["unit"]) == (25, 10, 150, "EUR")

    def offered(text):
        return "review_metrics" in {t["function"]["name"] for t in assistant.tool_specs(P, text)}

    assert offered("Is anything unusual this week?") and offered("Every Monday, summarize how our metrics did")
    assert not offered("What is the revenue per country?")
    assert "call review_metrics once" in assistant._system(P, assistant.tool_specs(P, "How are our numbers?"))


@pytest.mark.parametrize("args", [{}, {"period": "month"}])
def test_apps_can_ask_for_it(lake, args):  # noqa: F811
    from openlakehouse.routers import mcp

    assert _post(lake, **REVENUE).status_code == 201
    res = mcp.call_tool(P, {"name": "review_metrics", "arguments": args})
    assert not res["isError"] and res["structuredContent"]["period"] == args.get("period", "week")
