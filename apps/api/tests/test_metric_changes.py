"""Why a metric changed: which groups made the difference between two periods (ADR-0104)."""

from __future__ import annotations

from datetime import date

import pytest
from openlakehouse import metric_changes as mc
from openlakehouse import metric_defs as md
from test_agent import env as agent  # noqa: F401 - the assistant with a scripted model
from test_metric_defs import REVENUE, _post, lake  # noqa: F401 - orders of January and February

FEBRUARY = {"since": "2026-02-01", "until": "2026-03-01"}
D = date.fromisoformat


@pytest.mark.parametrize(
    ("asked", "before", "after"),
    [
        ({}, ("2026-10-01", "2026-11-01"), ("2026-11-01", "2026-12-01")),  # the last complete month
        ({"period": "week"}, ("2026-12-07", "2026-12-14"), ("2026-12-14", "2026-12-21")),
        ({"compare": "year_before"}, ("2025-11-01", "2025-12-01"), ("2026-11-01", "2026-12-01")),
        (FEBRUARY, ("2026-01-01", "2026-02-01"), ("2026-02-01", "2026-03-01")),  # not the 28 days before it
        ({"since": "2026-02-01", "period": "month"}, ("2026-01-01", "2026-02-01"), ("2026-02-01", "2026-03-01")),
        ({"since": "2026-10-01", "until": "2027-01-01"}, ("2026-07-01", "2026-10-01"), ("2026-10-01", "2027-01-01")),
        # This month so far, with the same days of the month before.
        ({"since": "2026-12-01"}, ("2026-11-01", "2026-11-27"), ("2026-12-01", "2026-12-27")),
        ({"since": "2026-03-01", "until": "2026-03-31"}, ("2026-02-01", "2026-03-01"), ("2026-03-01", "2026-03-31")),
        ({"since": "2026-05-05", "until": "2026-05-15"}, ("2026-04-25", "2026-05-05"), ("2026-05-05", "2026-05-15")),
        ({"since": "2026-05-05", "until": "2026-05-06"}, ("2026-05-04", "2026-05-05"), ("2026-05-05", "2026-05-06")),
        (
            {"since": "2028-02-29", "until": "2028-03-01", "compare": "year_before"},
            ("2027-02-28", "2027-03-01"),
            ("2028-02-29", "2028-03-01"),
        ),
    ],
)
def test_a_period_is_compared_with_the_same_part_of_the_one_before(asked, before, after):
    got = mc.spans(mc.ChangeQuery(**asked), D("2026-12-26"))
    assert got == (tuple(map(D, before)), tuple(map(D, after)))


@pytest.mark.parametrize(
    ("asked", "why"),
    [
        ({"until": "2026-02-01"}, "since together with until"),
        ({"since": "2026-02-01", "until": "2026-02-01"}, "after since"),
        ({"since": "yesterday"}, "date like"),
        ({"since": "2024-01-01", "until": "2026-01-01", "compare": "year_before"}, "at most one year"),
    ],
)
def test_periods_that_cannot_be_compared(asked, why):
    with pytest.raises(md.MetricError, match=why):
        mc.spans(mc.ChangeQuery(**asked), D("2026-12-26"))


@pytest.mark.parametrize(
    ("expression", "sums"),
    [
        ("sum(amount)", True),
        ("COUNT(*)", True),
        ("sum(a) - sum(b)", True),
        ("100 * (sum(a) + count(b)) / 2", True),
        ("sum(a) FILTER (WHERE b > 1)", True),
        ("count(DISTINCT a)", False),
        ("avg(a)", False),
        ("sum(a) / count(*)", False),
        ("sum(a) * sum(b)", False),
        ("sum(a) + 1", False),
        ("max(a)", False),
    ],
)
def test_which_metrics_add_up(expression, sums):
    assert mc.adds_up(expression) is sums


def test_a_change_is_split_into_the_groups_that_made_it(lake):  # noqa: F811
    assert _post(lake, **REVENUE).status_code == 201
    assert _post(lake, "/revenue/explain", "viewer", **FEBRUARY).status_code == 403
    out = _post(lake, "/revenue/explain", "analyst", **FEBRUARY).json()
    assert (out["before"]["value"], out["after"]["value"], out["change"], out["change_pct"]) == (10, 25, 15, 150)
    (country,) = out["dimensions"]
    assert out["adds_up"] and country["by"] == "country" and country["groups"] == 2
    got = [(r["value"], r["before"], r["after"], r["change"], r["change_pct"]) for r in country["rows"]]
    assert got == [("SE", 10, 20, 10, 100), ("NO", None, 5, 5, None)]
    assert sum(r["change"] for r in country["rows"]) == out["change"]
    assert "revenue was 25 EUR from 2026-02-01 to 2026-02-28, and 10 EUR from 2026-01-01" in out["summary"]
    assert "SE from 10 to 20 (+10, +100%); NO from no value to 5 (+5)" in out["summary"]

    only = {**FEBRUARY, "filters": [{"column": "country", "value": "SE"}]}
    out = _post(lake, "/revenue/explain", "analyst", **only).json()
    assert out["change"] == 10 and out["dimensions"] == []  # it is one country already


def test_groups_of_an_average_do_not_add_up(lake):  # noqa: F811
    mean = {**REVENUE, "name": "mean_order", "expression": "avg(amount)"}
    assert _post(lake, **mean).status_code == 201
    out = _post(lake, "/mean_order/explain", **FEBRUARY).json()
    assert out["change"] == 2.5 and not out["adds_up"]
    rows = {r["value"]: r["change"] for r in out["dimensions"][0]["rows"]}
    assert rows == {"SE": 10, "NO": None}  # Norway had no orders in January, so there is no change to speak of
    assert "do not add up" in out["summary"] and "NO from no value to 5 (cannot be compared)" in out["summary"]


@pytest.mark.parametrize(
    ("body", "metric", "why"),
    [
        ({}, {}, "Its data runs from 2026-01-05 to 2026-02-11"),
        ({**FEBRUARY, "by": ["amount"]}, {}, "cannot be split"),
        (FEBRUARY, {"time_column": None}, "no time column"),
    ],
)
def test_says_why_there_is_no_answer(lake, body, metric, why):  # noqa: F811
    assert _post(lake, **{**REVENUE, **metric}).status_code == 201
    r = _post(lake, "/revenue/explain", **{"since": "2020-01-01", "until": "2020-02-01", **body})
    assert r.status_code == 400 and why in r.json()["detail"]
    assert _post(lake, "/nothing/explain").status_code == 404


def _explain(rows, **metric):
    m = md.MetricIn(**{**REVENUE, "dimensions": ["small", "large"], **metric})

    def run(sql):
        return next((r for name, r in rows.items() if f'"{name}" AS "group"' in sql), rows[None])

    return mc.explain(m, mc.ChangeQuery(**FEBRUARY), D("2026-12-26"), run)


def test_the_dimension_that_tells_the_most_comes_first():
    """Everything in ``small`` halved, as the total did. In ``large``, one group made the whole difference."""
    out = _explain(
        {
            None: [(200, 100, 9, 9)],
            "small": [("a", 150, 75, 5, 5, 2), ("b", 50, 25, 4, 4, 2)],
            "large": [(f"g{i}", 110, 10, 1, 1, 7) if i == 0 else (f"g{i}", 15, 15, 1, 1, 7) for i in range(7)],
        }
    )
    assert [d["by"] for d in out["dimensions"]] == ["large", "small"]
    assert len(out["dimensions"][0]["rows"]) == mc.SHOWN and out["dimensions"][0]["others"] == 0
    assert "others" not in out["dimensions"][1] and "tells" not in out["dimensions"][0]


def test_a_dimension_with_one_group_is_left_out():
    out = _explain({None: [(2, 1, 1, 1)], "small": [("a", 2, 1, 1, 1, 1)], "large": [("x", 2, 1, 1, 1, 1)]})
    assert out["dimensions"] == [] and "no dimension that tells more" in out["summary"]


def test_the_assistant_and_apps_can_ask_why(lake, monkeypatch):  # noqa: F811
    from openlakehouse import agent as assistant
    from openlakehouse.security import Principal

    assert _post(lake, **REVENUE).status_code == 201
    analyst = Principal("a", "a", "analyst")

    def offered(text):
        return "explain_metric_change" in {t["function"]["name"] for t in assistant.tool_specs(analyst, text)}

    assert offered("Why did revenue drop in February?") and offered("What drove the increase in sales?")
    assert offered("Traffic went down last month. Where?") and offered("Were there fewer orders than in May?")
    assert not offered("What is the revenue per country?")
    system = assistant._system(analyst, assistant.tool_specs(analyst, "Why did revenue drop?"))
    assert "do not make up a cause" in system
    monkeypatch.setattr(assistant.metric_defs, "names_for_prompt", lambda limit=40: [])
    assert not offered("Why did revenue drop?")  # there is no metric to explain
