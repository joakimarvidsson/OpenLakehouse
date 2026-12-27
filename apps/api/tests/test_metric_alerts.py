"""Alerts on metrics (ADR-0097): which period is compared, when it is an alert, and whose rights it uses."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest
from openlakehouse import metric_alerts as ma
from test_metric_defs import REVENUE, _post, agent, lake  # noqa: F401 - revenue: 10 in January, 25 in February

NOW = datetime(2026, 3, 1, 6, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    ("today", "period", "want"),
    [
        ("2026-03-01", "day", ("2026-02-27", "2026-02-28", "2026-03-01")),
        ("2026-03-04", "week", ("2026-02-16", "2026-02-23", "2026-03-02")),
        ("2026-01-15", "month", ("2025-11-01", "2025-12-01", "2026-01-01")),
        ("2026-02-15", "quarter", ("2025-07-01", "2025-10-01", "2026-01-01")),
        ("2026-02-15", "year", ("2024-01-01", "2025-01-01", "2026-01-01")),
    ],
)
def test_only_complete_periods_are_compared(today, period, want):
    assert ma.last_periods(date.fromisoformat(today), period) == tuple(date.fromisoformat(d) for d in want)


@pytest.fixture
def alerts(lake, monkeypatch):  # noqa: F811
    monkeypatch.setattr(ma, "utcnow", lambda: NOW)
    assert _post(lake, **REVENUE).status_code == 201

    def call(method="GET", path="", role="analyst", **body):
        return lake["req"](method, f"/metric-alerts{path}", role, **({"json": body} if body else {}))

    return call


def _new(alerts, **body):
    r = alerts("POST", **{"metric": "revenue", "op": "above", "threshold": 0, **body})
    assert r.status_code == 201, r.text
    return r.json()


def test_values_and_changes_are_compared_with_the_limit(alerts):
    everything = _new(alerts, threshold=34)
    assert (everything["value"], everything["state"], everything["unit"]) == (35.0, "alert", "EUR")
    assert _new(alerts, threshold=35)["state"] == "ok"  # above, not equal
    month = _new(alerts, period="month", op="below", threshold=30)
    assert (month["value"], month["compared"], month["state"]) == (25.0, 25.0, "alert")
    change = _new(alerts, period="month", measure="change_pct", threshold=100)
    assert (change["value"], change["compared"], change["state"]) == (25.0, 150.0, "alert")
    only = [{"column": "country", "value": "NO"}]
    assert _new(alerts, period="month", filters=only, op="below", threshold=6)["value"] == 5.0
    # Nothing to compare with is said, and is not an alert.
    none = _new(alerts, period="month", measure="change_pct", filters=only, op="below", threshold=0)
    assert (none["value"], none["compared"], none["state"]) == (5.0, None, "no_data")
    assert _new(alerts, period="day", op="below", threshold=1)["state"] == "no_data"
    assert alerts(path="/active").json() == {"count": 4}
    assert [a["state"] for a in alerts().json()] == ["alert"] * 4 + ["ok", "no_data", "no_data"]


def test_an_alert_says_which_groups_made_the_difference(alerts, lake, monkeypatch):  # noqa: F811, ADR-0105
    from openlakehouse import metric_changes

    month = _new(alerts, period="month", threshold=20)
    assert month["state"] == "alert"
    assert (month["why"]["by"], month["why"]["change"], month["why"]["change_pct"]) == ("country", 15, 150)
    assert [(r["value"], r["change"]) for r in month["why"]["rows"]] == [("SE", 10), ("NO", 5)]
    assert _new(alerts, period="month", threshold=30)["why"] is None  # no alert, nothing to explain
    assert _new(alerts, threshold=20)["why"] is None  # of all data, so there is no period before
    only = [{"column": "country", "value": "SE"}]
    assert _new(alerts, period="month", threshold=5, filters=only)["why"] is None  # one group already

    def broken(*a):
        raise ValueError("no")

    monkeypatch.setattr(metric_changes, "explain", broken)
    again = alerts("POST", f"/{month['id']}/check").json()
    assert again["state"] == "alert" and again["why"] is None  # it is an alert all the same


@pytest.mark.parametrize(
    ("body", "status", "why"),
    [
        ({"metric": "nope"}, 404, "There is no metric"),
        ({"measure": "change_pct"}, 422, "needs a period"),
        ({"filters": [{"column": "status", "value": "paid"}]}, 422, "Its dimensions: country"),
        ({"cron": "*/5 * * * *"}, 422, "a metric can be checked at most once an hour"),
        ({"timezone": "Mars/Base"}, 422, "Mars"),
    ],
)
def test_alerts_that_cannot_work_are_refused(alerts, body, status, why):
    r = alerts("POST", **{"metric": "revenue", "op": "above", "threshold": 1, **body})
    assert r.status_code == status and why in r.text


def test_a_metric_without_time_has_no_periods(alerts, lake):  # noqa: F811
    assert _post(lake, **{**REVENUE, "name": "timeless", "time_column": None}).status_code == 201
    r = alerts("POST", metric="timeless", op="above", threshold=1, period="day")
    assert r.status_code == 422 and "no time column" in r.text


def test_alerts_are_private_and_can_be_paused(alerts):
    a = _new(alerts)
    path = f"/{a['id']}"
    assert alerts(role="engineer").json() == [] and alerts(path="/active", role="engineer").json() == {"count": 0}
    for method, sub in (("DELETE", ""), ("POST", "/check")):
        assert alerts(method, path + sub, role="engineer").status_code == 404
    assert alerts("POST", role="viewer", metric="revenue", op="above", threshold=1).status_code == 403
    paused = alerts("PATCH", path, enabled=False).json()
    assert paused["next_check_at"] is None and alerts(path="/active").json() == {"count": 0}
    assert ma.fire_due_alerts(NOW + timedelta(days=400)) == []
    assert alerts("PATCH", path, enabled=True).json()["next_check_at"]
    assert alerts("DELETE", path).status_code == 204 and alerts().json() == []


def test_due_alerts_are_checked_and_problems_stay_on_them(alerts, lake, monkeypatch):  # noqa: F811
    from openlakehouse.db import MetricAlert, User, session_scope

    a = _new(alerts, threshold=100)
    assert a["state"] == "ok"
    with session_scope() as db:
        since = db.get(MetricAlert, a["id"]).state_since
    ran = []
    monkeypatch.setattr(ma._pool, "submit", lambda fn, i: (ran.append(i), fn(i)))
    later = datetime.now(UTC) + timedelta(days=2)
    monkeypatch.setattr(ma, "utcnow", lambda: later)
    assert lake["req"]("PUT", "/metric-definitions/revenue", "engineer", json={**REVENUE, "filter": ""}).is_success
    assert ma.fire_due_alerts() == [a["id"]] == ran
    (now,) = alerts().json()
    assert now["value"] == 134.0 and now["state"] == "alert" and now["next_check_at"] > later.isoformat()
    with session_scope() as db:
        assert db.get(MetricAlert, a["id"]).state_since != since
    assert ma.fire_due_alerts() == []  # not before its next time

    assert lake["req"]("DELETE", "/metric-definitions/revenue", "engineer").status_code == 204
    gone = alerts("POST", f"/{a['id']}/check").json()
    assert gone["state"] == "error" and "There is no metric" in gone["error"] and gone["unit"] == ""

    with session_scope() as db:
        db.get(User, db.get(MetricAlert, a["id"]).owner_id).role = "viewer"
        db.commit()
    ma.check(a["id"])
    assert "may no longer query" in alerts().json()[0]["error"]


def test_the_assistant_proposes_an_alert_that_can_be_set(alerts, lake, monkeypatch):  # noqa: F811, ADR-0106
    from openlakehouse import agent as assistant
    from openlakehouse import drafts
    from openlakehouse.security import Principal
    from test_agent import call as says

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW

    monkeypatch.setattr(drafts, "datetime", Clock)
    asked = {"metric": "Revenue", "measure": "change_pct", "period": "month", "op": "above", "threshold": 100}
    lake["local"].script = [
        says("propose_metric_alert", {**asked, "metric": "sales"}),
        says("propose_metric_alert", {**asked, "op": "below", "threshold": 10}, "c2"),
        says("propose_metric_alert", asked, "c3"),
        {"content": "I proposed the alert."},
    ]
    out = lake["turn"]("analyst", "Tell me when revenue doubles").json()
    told = [m["content"] for m in lake["local"].requests[-1]["messages"] if m["role"] == "tool"]
    assert "metrics are ['revenue']" in told[0] and "threshold is negative" in told[1]
    assert "it would show at once" in told[2]
    (found,) = out["proposals"]
    assert (found["kind"], found["value"], found["compared"], found["reached"]) == ("metric_alert", 25, 150, True)
    assert found["alert"]["timezone"] is None and alerts().json() == []  # nothing is set yet
    made = alerts("POST", **{**found["alert"], "timezone": "Europe/Oslo"})
    assert made.status_code == 201 and made.json()["state"] == "alert"

    def offered(role, text):
        specs = assistant.tool_specs(Principal("a", "a", role), text)
        return "propose_metric_alert" in {t["function"]["name"] for t in specs}

    assert offered("analyst", "Let me know if sales go down") and not offered("viewer", "Alert me when sales drop")
    assert not offered("analyst", "What is the revenue?")


def test_numbers_do_not_stand_in_for_an_alert(alerts, lake):  # noqa: F811, ADR-0106
    """Asked to be told when a metric falls, a small model looked up the last months and stopped there."""
    from openlakehouse.agent import ALERT_NOW
    from test_agent import call as says

    look = says("query_metric", {"metric": "revenue", "grain": "month", "op": "below", "threshold": 0.8})
    alert = {"metric": "revenue", "measure": "change_pct", "period": "month", "op": "below", "threshold": -20}
    answer = {"content": "Revenue rose last month."}
    lake["local"].script = [look, answer, says("propose_metric_alert", alert, "c2"), {"content": "I proposed it."}]
    out = lake["turn"]("analyst", "Tell me when revenue falls by more than 20% in a month").json()
    assert [x["kind"] for x in out["proposals"]] == ["metric_alert"] and out["answer"] == "I proposed it."
    sent = [m["content"] for m in lake["local"].requests[-1]["messages"]]
    assert ALERT_NOW in sent and any("call propose_metric_alert" in str(m) for m in sent[:4])
    lake["local"].script = [answer, answer]  # about the past: asked once only
    out = lake["turn"]("analyst", "Tell me when revenue was highest").json()
    assert out["answer"] == answer["content"] and out["proposals"] == [] and not lake["local"].script


def test_an_alert_for_a_rise_when_the_user_speaks_of_a_fall_is_sent_back(alerts, lake):  # noqa: F811, ADR-0170
    from test_agent import call as says

    rise = {"metric": "revenue", "measure": "change_pct", "period": "month", "op": "above", "threshold": 20}
    fall = {**rise, "op": "below", "threshold": -20}

    def proposed(question, *calls):
        script = [says("propose_metric_alert", c, f"c{i}") for i, c in enumerate(calls)]
        lake["local"].script = [*script, {"content": "I proposed the alert."}]
        out = lake["turn"]("analyst", question).json()
        assert not lake["local"].script
        return [(x["alert"]["op"], x["alert"]["threshold"]) for x in out["proposals"]]

    question = "Tell me when revenue falls by more than 20% in a month"
    assert proposed(question, rise, fall) == [("below", -20)]
    told = [m["content"] for m in lake["local"].requests[-1]["messages"] if m["role"] == "tool"]
    assert "told of a fall, and this alert is for a rise" in told[0]
    assert proposed(question, rise, rise) == [("above", 20)]  # the model insists
    assert proposed("Tell me when revenue rises by more than 20%", fall, rise) == [("above", 20)]
    assert proposed("Tell me when revenue rises or falls by 20%", rise) == [("above", 20)]


@pytest.mark.parametrize(
    ("args", "why"),
    [
        ({"measure": "change_pct"}, "needs a period"),
        ({"threshold": "many"}, "threshold: "),
        ({"cron": "* * * * *"}, "at most once an hour"),
        ({"filters": [{"column": "status", "value": "paid"}]}, "Its dimensions: country"),
    ],
)
def test_the_assistant_is_told_what_is_wrong_with_an_alert(alerts, args, why):
    from openlakehouse import drafts
    from openlakehouse.security import Principal

    with pytest.raises(ValueError, match=why):
        drafts.check_alert(Principal("a", "a", "analyst"), {"metric": "revenue", "op": "above", "threshold": 1, **args})


def _history(period, *values, now=100.0):
    """Values of the periods before the one that starts on Monday 2 March 2026, the latest first."""
    start = date(2026, 3, 2)
    step = timedelta(days=7)  # also right for days: the same day of earlier weeks
    found = {start: now} | {start - step * (i + 1): v for i, v in enumerate(values)}
    return ma.against_usual(found, start, period, 3)


def test_what_is_usual_comes_from_the_history():
    steady = (100, 104, 96, 102, 98, 100, 103, 97)
    m = _history("week", *steady, now=101)
    assert m.compared < 1 and m.usual["low"] < 96 and m.usual["high"] > 104 and m.usual["periods"] == 8
    assert _history("week", *steady, now=60).compared > 3
    assert _history("week", *steady[:7], 9000, now=60).compared > 3  # an old outlier hides nothing
    assert _history("week", *[100] * 8, now=102).compared == 2  # no spread at all: 1% of the value is
    assert _history("week", *[100] * 4, now=5) == ma.Measured(5, None)  # too little history
    assert _history("week", *steady, now=None).compared is None
    assert _history("week", 1, 9, 2, 8, 1, 9).usual["low"] == 0  # a count is never below 0


def test_a_day_is_compared_with_the_same_day_of_earlier_weeks():
    start = date(2026, 3, 1)  # a Sunday, when little happens
    found = {start - timedelta(days=i): 10.0 if i % 7 == 0 else 500.0 for i in range(57)}
    m = ma.against_usual(found, start, "day", 3)
    assert (m.value, m.compared, m.usual["periods"]) == (10, 0, 8)


def test_an_alert_for_something_unusual(alerts, lake, monkeypatch):  # noqa: F811, ADR-0107
    r = alerts("POST", metric="revenue", measure="unusual", period="month")
    assert r.status_code == 201 and (r.json()["op"], r.json()["threshold"]) == ("above", 3)
    assert r.json()["state"] == "no_data" and r.json()["value"] == 25  # two months are no history
    for body, why in (({"period": "year"}, "needs a period"), ({}, "needs a period"), ({"threshold": 0}, "above 0")):
        bad = alerts(
            "POST",
            **{"metric": "revenue", "measure": "unusual", "period": "week" if why == "above 0" else None, **body},
        )
        assert bad.status_code == 422 and why in bad.text

    found = ma.Measured(25, 5.0, {"low": 40, "high": 60, "periods": 12})
    monkeypatch.setattr(ma, "measure", lambda *a: found)
    again = alerts("POST", f"/{r.json()['id']}/check").json()
    assert again["state"] == "alert" and again["usual"] == {"low": 40, "high": 60, "periods": 12}
    assert again["why"]["by"] == "country"
