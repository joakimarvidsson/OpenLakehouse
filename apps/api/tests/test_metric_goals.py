"""Goals on metrics, and whether the current period will reach them (ADR-0111)."""

from __future__ import annotations

import random
from datetime import date, timedelta

import pytest
from openlakehouse import metric_defs as md
from openlakehouse import metric_forecast, metric_goals, metric_review
from openlakehouse.security import Principal
from test_metric_defs import REVENUE, _post, agent, lake  # noqa: F401 - orders of January and February 2026

P = Principal("a", "a", "analyst")
TODAY = date(2026, 12, 21)  # 20 complete days of the month, 11 to go
GOAL = {"period": "month", "value": 3100}


def _metric(goal=GOAL, **extra):
    return md.MetricIn(**{**REVENUE, "unit": "", "goal": goal, **extra})


def _progress(goal=GOAL, *, per_day=100, days=182, late=0, today=TODAY, **extra):
    def query(_p, _name, q):
        if not q.grain:
            assert (q.since, q.until) == ("2026-12-01", "2026-12-21")
            return {"metric": "revenue", "rows": [[per_day]]}
        rows = [[f"{today - timedelta(days=i)} 00:00:00", per_day] for i in range(days, late, -1)]
        return {"metric": "revenue", "rows": rows}

    return metric_goals.progress(P, _metric(goal, **extra), today, query)


def test_a_sum_is_what_there_is_plus_a_forecast_of_the_rest():
    out = _progress()
    assert (out["so_far"], out["expected"], out["low"], out["high"]) == (2000, 3100, 3100, 3100)
    assert (out["since"], out["until"], out["data_until"]) == ("2026-12-01", "2027-01-01", "2026-12-20")
    assert out["status"] == "on_track"
    assert out["summary"] == (
        "Goal of revenue for this month (2026-12-01 to 2026-12-31): at least 3100. On track. So far 2000, "
        "data until 2026-12-20. Expected at the end 3100."
    )


@pytest.mark.parametrize(
    ("goal", "status"),
    [
        ({"value": 2000}, "reached"),
        ({"value": 3101}, "behind"),
        ({"value": 3200, "direction": "at_most"}, "on_track"),
        ({"value": 3000, "direction": "at_most"}, "behind"),
        ({"value": 1999, "direction": "at_most"}, "missed"),
    ],
)
def test_what_it_says(goal, status):
    assert _progress({"period": "month", **goal})["status"] == status


def test_a_goal_inside_the_range_could_go_either_way():
    for direction in ("at_least", "at_most"):
        assert metric_goals._status(direction, 100, 50, 98, 90, 106) == "close"
        assert metric_goals._status(direction, 100, 50, 103, 90, 106) == "close"


def test_an_average_is_compared_as_it_is():
    out = _progress({"period": "month", "value": 90}, expression="AVG(amount)")
    assert (out["so_far"], out["expected"], out["low"], out["status"]) == (100, 100, None, "on_track")
    assert _progress(expression="AVG(amount)")["status"] == "behind"
    first = _progress(expression="AVG(amount)", today=date(2026, 12, 1))
    assert (first["so_far"], first["status"]) == (None, "unknown")


def test_missing_data_is_not_counted_as_zero():
    late = _progress(late=5)
    assert (late["so_far"], late["expected"], late["data_until"]) == (1500, 3100, "2026-12-15")
    assert _progress(days=5)["status"] == "unknown"  # too little to forecast from
    assert _progress(days=0)["status"] == "unknown"
    assert _progress({"period": "month", "value": 500}, days=5)["status"] == "reached"


@pytest.mark.parametrize(("year", "days"), [(2027, 365), (2028, 366)])
def test_yearly_goals_cover_the_first_complete_day_but_not_a_previous_year(year, days):
    goal = {"period": "year", "value": 1}
    first = _progress(goal, today=date(year, 1, 1), days=57)
    assert (first["status"], first["so_far"], first["expected"]) == ("unknown", 0, None)
    for day in (2, 3):
        out = _progress(goal, today=date(year, 1, day), days=57)
        assert (out["status"], out["so_far"]) == ("reached", 100 * (day - 1))
        assert (out["expected"], out["low"], out["high"]) == (100 * days,) * 3
    stale = _progress(goal, today=date(year, 1, 2), days=57, late=1)
    assert (stale["status"], stale["expected"]) == ("unknown", None)
    short = _progress(goal, today=date(year, 1, 2), days=5)
    assert (short["status"], short["expected"]) == ("reached", None)


def test_the_range_of_a_sum_holds_most_of_the_time():
    rng = random.Random(5)  # noqa: S311 - not for security
    held = 0
    for _ in range(60):
        v = [(200 if i % 7 < 5 else 60) + rng.gauss(0, 20) for i in range(202)]
        rest, room = metric_forecast.predict_sum(v[:182], 20)
        held += abs(rest - sum(v[182:])) <= room
    assert held >= 48


def test_the_review_says_how_the_goals_are_doing():
    metrics = [_metric(), _metric(None, name="other")]

    def query(_p, name, q):
        day, rows = date.fromisoformat(q.since), []
        while day < date.fromisoformat(q.until):
            rows.append([str(day), 100])
            day += timedelta(days=1)
        return {"metric": name, "rows": rows}

    out = metric_review.review(P, metrics, "day", TODAY, query)
    assert [(g["metric"], g["status"]) for g in out["goals"]] == [("revenue", "on_track")]
    assert out["summary"].endswith("Expected at the end 3100.")


def test_a_goal_is_saved_with_the_metric_and_kept_by_older_clients(lake):  # noqa: F811
    assert _post(lake, **REVENUE | {"goal": GOAL, "time_column": None}).status_code == 422
    made = _post(lake, **REVENUE | {"goal": GOAL})
    assert made.status_code == 201, made.text
    want = {**GOAL, "direction": "at_least"}
    assert made.json()["goal"] == want
    put = lambda body: lake["req"]("PUT", "/metric-definitions/revenue", "engineer", json=body)  # noqa: E731
    assert put({**REVENUE, "description": "Changed"}).json()["goal"] == want
    got = lake["req"]("GET", "/metric-definitions/revenue/goal", "analyst")
    assert got.status_code == 200 and got.json()["goal"] == 3100
    assert lake["req"]("GET", "/metric-definitions/revenue/goal", "viewer").status_code == 403
    assert put({**REVENUE, "goal": None}).json()["goal"] is None
    assert lake["req"]("GET", "/metric-definitions/revenue/goal", "analyst").status_code == 400
    assert lake["req"]("GET", "/metric-definitions/nope/goal", "analyst").status_code == 404
