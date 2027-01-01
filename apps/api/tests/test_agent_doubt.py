"""A result that does not answer the question does not become an answer unnoticed (ADR-0221)."""

from __future__ import annotations

import pytest
from test_agent import call
from test_evals import model  # noqa: F401 — a scripted model

WRONG = "SELECT origin, sum(refugees) AS n FROM lakehouse.gld_x.fct_year GROUP BY 1 ORDER BY 2 DESC"
SUMS, RIGHT = "Syria has 79 million.", "Syria has 5 million."


@pytest.fixture()
def ask(model, control_db, monkeypatch):  # noqa: F811
    from openlakehouse import agent
    from openlakehouse.security import Principal

    columns = [
        {"name": "year", "type": "int", "doc": "Year"},
        {"name": "origin", "type": "string", "doc": "Country"},
        {"name": "refugees", "type": "long", "doc": "The same people are counted each year: never add years"},
    ]
    ran = []
    real = agent.mcp.call_tool

    def call_tool(p, params):
        if params["name"] != "run_sql":  # what the agent looks up itself
            return real(p, params)
        sql = params["arguments"]["sql"]
        ran.append(sql)
        # Once 2026 is complete, the freshness check asks which years exist.
        # The fixture has two countries in 2025 and no more recent observations.
        if sql.startswith("SELECT year, count(*) FROM "):
            counts = {"columns": [{"name": "year"}, {"name": "count"}], "rows": [[2025, 2]]}
            return {"isError": False, "content": [{"text": str(counts)}], "structuredContent": counts}
        people = 5 if "WHERE" in sql else 79
        rows = [["Syria", people * 1_000_000], ["Sudan", 3_000_000]]
        content = {"columns": [{"name": "origin"}, {"name": "n"}], "rows": rows}
        return {"isError": False, "content": [{"text": str(content)}], "structuredContent": content}

    monkeypatch.setattr(agent.mcp, "call_tool", call_tool)
    monkeypatch.setattr(agent, "_columns", lambda p, ns, table: columns)

    def ask(*script):
        ran.clear()
        model.script.extend(script)
        turn = agent.run(Principal("1", "u", "analyst"), [{"role": "user", "content": "Who fled the most?"}])
        assert not model.script
        return turn, ran, str(model.requests[-1]["messages"])

    return ask


def test_a_wrong_query_that_is_repeated_is_corrected(ask):
    wrong = call("run_sql", {"sql": WRONG})
    turn, ran, told = ask(wrong, wrong, {"content": RIGHT})
    assert ran[0] == WRONG and "WHERE year = (SELECT MAX(year)" in ran[1] and len(ran) == 2
    assert "this one ran instead" in told and turn.answer.startswith(RIGHT)
    assert "Note from OpenLakehouse" not in turn.answer
    assert [x["arguments"]["sql"] for x in turn.steps] == ran  # the steps show what ran


def test_an_answer_from_a_wrong_result_is_questioned_once_and_then_marked(ask):
    wrong = call("run_sql", {"sql": WRONG})
    turn, ran, told = ask(wrong, {"content": SUMS}, wrong, {"content": RIGHT})
    assert "told not to use" in told and len(ran) == 2 and "Note from OpenLakehouse" not in turn.answer
    turn, ran, _ = ask(wrong, {"content": SUMS}, {"content": SUMS})
    assert turn.answer.startswith(SUMS) and len(ran) == 1
    assert "check this answer before you use it, because refugees must not be added up over time" in turn.answer


def test_a_right_result_is_not_questioned(ask):
    right = call("run_sql", {"sql": WRONG.replace(" GROUP", " WHERE year = 2025 GROUP")})
    turn, _, told = ask(right, {"content": RIGHT})
    assert turn.answer.startswith(RIGHT) and "told not to use" not in told
