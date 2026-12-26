"""What is new in the data (ADR-0160): the newest numbers, and what stands out about them."""

from __future__ import annotations

from datetime import date, datetime, timedelta

import pytest
from openlakehouse import loadable, news
from openlakehouse.pipelines.base import Headline
from openlakehouse.pipelines.execution import discover_pipelines
from openlakehouse.security import Principal

RATE = Headline("Interest rate of the central bank of Japan", "gld_a.fct", "rate", "month", digits=2)
GOLD = Headline("Price of gold", "gld_a.fct", "price", "month", "USD per ounce")


def months(*values: float, end: date = date(2026, 12, 1)) -> list[tuple[date, float]]:
    n = end.year * 12 + end.month - 1
    days = [date(m // 12, m % 12 + 1, 1) for m in range(n - len(values) + 1, n + 1)]
    return list(zip(days, values, strict=True))


def test_a_record_after_many_years():
    out = news.describe(RATE, months(2.0, 1.75, *[0.5] * 120, 0.75, 1.0, 1.25, 1.5))
    assert (out["shown"], out["when"], out["change_shown"], out["year_before_shown"]) == (
        "1.50%",
        "Dec 2026",
        "+0.25 points",
        "0.50%",
    )
    assert "the highest since Aug 2016" in out["notes"] and out["score"] > 0.5
    assert out["summary"].startswith(
        "Interest rate of the central bank of Japan: 1.50% (Dec 2026), 1.25% before, 0.50% a year before. This is"
    )


def test_a_value_as_high_as_the_one_before_is_no_record():
    out = news.describe(RATE, months(*[0.5] * 60, 1.0, 1.0))
    assert out["notes"] == [] and out["score"] == 0 and out["summary"].endswith("a year before.")


def test_a_record_that_comes_every_month_counts_less_than_a_rare_one():
    always = news.describe(GOLD, months(*[1000.0 + i for i in range(100)]))
    rare = news.describe(GOLD, months(*[1000.0 + i % 7 for i in range(100)], 1010.0))
    assert "the highest since the data starts in 2018" in always["notes"][0]
    assert always["score"] < 0.1 < 0.9 < rare["score"]


def test_a_low_of_a_few_months_is_not_worth_a_word():
    out = news.describe(GOLD, months(*[1000.0 + 10 * (i % 5) for i in range(50)], 990.0, 1040.0, 1020.0))
    assert out["notes"] == []


def test_moves_of_prices_are_compared_in_percent():
    """Fifty dollars are much for gold at 100, and little at 4000."""
    cheap = [100.0 + 5 * (i % 2) for i in range(60)]
    dear = [4000.0 + 5 * (i % 2) for i in range(60)]
    assert news.describe(GOLD, months(*cheap, *dear, 4050.0))["notes"][0].startswith("the highest since")
    fall = news.describe(GOLD, months(*dear, 2000.0, 3000.0, 3600.0, 3000.0))
    assert "a bigger fall than" in fall["summary"]
    small = news.describe(GOLD, months(*cheap, *dear, 4050.0, 4010.0))
    assert small["notes"] == []


def test_a_gap_is_not_a_year_and_a_few_values_are_not_a_history():
    points = [*months(*[1.0] * 9, end=date(2024, 1, 1)), *months(1.0, 2.0)]
    assert news.describe(RATE, points)["year_before"] is None
    assert news.describe(RATE, months(1.0, 2.0, 3.0)) is None


@pytest.mark.parametrize(
    "value, unit, text",
    [
        (3.68, "%", "3.7%"),
        (0.25, "%", "0.25%"),
        (0.0, "%", "0.0%"),
        (40_830_000_000_000, "USD", "40.83 trillion USD"),
        (-150_200_000_000, "USD", "-150.2 billion USD"),
        (49_879.4, "USD", "49,879 USD"),
        (125.0, "USD per barrel", "125 USD per barrel"),
        (7.05, "USD per kg", "7.05 USD per kg"),
        (739, "contracts", "739 contracts"),
    ],
)
def test_numbers_for_people(value, unit, text):
    assert news.number(value, unit) == text


@pytest.mark.parametrize(
    "day, step, text",
    [
        (date(2026, 12, 4), 1, "4 Dec 2026"),
        (date(2026, 9, 30), 91, "the quarter to Sep 2026"),
        (date(2025, 1, 1), 365, "2025"),
    ],
)
def test_periods_for_people(day, step, text):
    assert news.when(day, step) == text


def test_headlines_are_about_gold_tables_of_their_pipeline():
    pipelines = [p for p in discover_pipelines().values() if p.headlines]
    assert len(pipelines) >= 12
    for p in pipelines:
        for h in p.headlines:
            assert h.table in loadable.gold_tables(p), h
    titles = [h.title for p in pipelines for h in p.headlines]
    assert len(set(titles)) == len(titles)


@pytest.fixture
def loaded(control_db, monkeypatch):
    """Two pipelines that ran, and the queries that were made for their news."""
    from openlakehouse.db import PipelineRun, session_scope
    from openlakehouse.pipelines.base import Pipeline
    from openlakehouse.routers import catalog

    def pipeline(name, *headlines):
        return Pipeline(name=name, title=name, description="", domain="x", steps=[], headlines=headlines)

    plugins = {
        "banks": pipeline("banks", RATE, Headline("Gone", "gld_a.fct", "gone", "month")),
        "goods": pipeline("goods", Headline("Price of gold", "gld_b.fct", "price", "month", "USD per ounce")),
        "never_ran": pipeline("never_ran", Headline("Nothing", "gld_c.fct", "x", "month")),
    }
    monkeypatch.setattr(news, "runner", lambda: type("R", (), {"pipelines": plugins}))
    monkeypatch.setattr(news, "_cache", {})
    seen, asked = {"gld_a.fct", "gld_b.fct", "gld_c.fct"}, []
    monkeypatch.setattr(catalog, "seen_by", lambda p, env, tables: tables & seen)

    def rows(sql):
        asked.append(sql)
        if "gone" in sql:
            raise RuntimeError("Binder Error")
        values = [0.5] * 100 + [1.0] if "rate" in sql else [4000.0, 4100.0] * 30
        return [[datetime(d.year, d.month, d.day), v] for d, v in reversed(months(*values))]

    monkeypatch.setattr(news, "_rows", rows)

    def ran(name):
        with session_scope() as db:
            at = datetime(2026, 12, 26) + timedelta(minutes=db.query(PipelineRun).count())
            db.add(PipelineRun(pipeline=name, status="succeeded", triggered_by="t", params={}, finished_at=at))
            db.commit()

    assert not news.loaded()
    ran("banks")
    ran("goods")
    return {"seen": seen, "asked": asked, "ran": ran}


ANN = Principal("1", "ann", "analyst")


def ask(**args):
    from openlakehouse.routers import mcp

    res = mcp.call_tool(ANN, {"name": "whats_new", "arguments": args})
    assert not res["isError"], res
    return [(n["summary"].split(":")[0], n["unusual"]) for n in res["structuredContent"]["news"]]


def test_the_unusual_comes_first_and_one_missing_number_hides_no_other(loaded):
    assert ask() == [("Interest rate of the central bank of Japan", True), ("Price of gold", False)]
    assert ask(limit=1) == [("Interest rate of the central bank of Japan", True)]


def test_a_topic_leaves_out_the_rest(loaded):
    assert ask(topic="gold") == [("Price of gold", False)]
    assert ask(topic="interest rates in Japan") == [("Interest rate of the central bank of Japan", True)]
    assert ask(topic="tulips") == []


def test_each_run_is_read_once_until_the_next(loaded):
    ask(), ask(topic="gold")
    assert len(loaded["asked"]) == 3
    loaded["ran"]("goods")
    ask()
    assert len(loaded["asked"]) == 4 and "gld_b.fct" in loaded["asked"][-1]


def test_nobody_reads_news_of_a_table_they_may_not_see(loaded):
    assert len(ask()) == 2  # somebody who may see both was here before
    loaded["seen"].discard("gld_a.fct")
    assert ask() == [("Price of gold", False)]
    loaded["seen"].clear()
    assert ask() == []


def test_the_page_and_the_assistant(loaded, client_for):
    from openlakehouse import agent

    assert client_for("viewer").get("/api/pipelines/news").status_code == 403
    r = client_for("analyst").get("/api/pipelines/news", params={"limit": 1})
    assert r.status_code == 200, r.text
    (first,) = r.json()
    assert first["table"] == "gld_a.fct" and first["recent"][-2:] == [0.5, 1.0] and first["period"] == "2026-12-01"

    def offered(text):
        return "whats_new" in {t["function"]["name"] for t in agent.tool_specs(ANN, text)}

    assert offered("What is new in our data?") and offered("Any news on gold?") and offered("What's happening lately?")
    assert not offered("How many customers are in Sweden?")
    # A small model took the three countries among the news for all countries.
    assert not offered("Which country has the highest inflation now, and what does the OECD expect for it next year?")
    assert not offered("What was the lowest price of wheat since 2020?")
    assert "call whats_new once" in agent._system(ANN, agent.tool_specs(ANN, "What is new?"))


def test_the_assistant_gets_no_such_tool_before_data_is_loaded(control_db):
    from openlakehouse import agent

    assert "whats_new" not in {t["function"]["name"] for t in agent.tool_specs(ANN, "What is new?")}


@pytest.fixture
def client_for(control_db):
    from fastapi.testclient import TestClient
    from openlakehouse.db import User, session_scope
    from openlakehouse.main import create_app
    from openlakehouse.security import hash_password, issue_token

    client = TestClient(create_app(run_startup=False))

    def get(role):
        with session_scope() as db:
            u = User(username=role, display_name=role, role=role, password_hash=hash_password("x" * 12))
            db.add(u)
            db.commit()
            client.headers["Authorization"] = f"Bearer {issue_token(u)[0]}"
        return client

    return get
