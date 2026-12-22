"""Numbers an answer states without having looked them up (ADR-0067)."""

from __future__ import annotations

import pytest
from openlakehouse.grounding import not_looked_up
from test_agent import call, env  # noqa: F401 — the agent test fixture

ROWS = '{"rows": [["ann", 14.5], ["bob", 1234567.891], ["share", 0.2534]]}'


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        ("ann has 14.50.", []),
        ("ann has 14.5, bob has 1,234,567.89.", []),
        ("bob has about 1.23 million.", []),
        ("The share is 25%, or 25.3 percent.", []),
        ("bob has 20.0 in total.", ["20.0"]),
        ("bob has 1.5 million and ann 99", ["1.5 million", "99"]),
        ("I looked at 2 tables:\n1. fct_orders\n2. dim_2024", []),
        ("Run run-42 failed on 2026-12-18 at 06:00 with version 1.2.0.", []),
        ("Use `LIMIT 500` or\n```sql\nSELECT 777\n```", []),
        ("99 and 99 again", ["99"]),
    ],
)
def test_only_numbers_that_no_source_holds_are_reported(answer, expected):
    assert not_looked_up(answer, [ROWS], used_tools=True) == expected


def test_without_any_tool_small_counts_are_reported_too():
    assert not_looked_up("There are 3 orders.", ["How many orders?"], used_tools=False) == ["3"]
    assert not_looked_up("The top 3 are listed.", ["Show the top 3"], used_tools=False) == []


def test_a_made_up_number_is_challenged_once_and_then_flagged(env):  # noqa: F811
    looked = call("run_sql", {"sql": "SELECT count(*) AS n FROM lakehouse.gld_sales.fct_orders"})
    env["local"].script = [{"content": "There are 20 orders."}, looked, {"content": "There are 42 orders."}]
    out = env["turn"]("analyst", "How many orders?").json()
    assert (out["answer"], out["unverified"]) == ("There are 42 orders.", [])
    asked = env["local"].requests[1]["messages"][-1]
    assert asked["role"] == "user" and "You stated 20," in asked["content"]
    env["local"].script = [{"content": "There are 20 orders."}, {"content": "There are 20 orders."}]
    out = env["turn"]("analyst", "How many orders?").json()
    assert (out["answer"], out["unverified"]) == ("There are 20 orders.", ["20"])
    # The note is kept with the saved conversation.
    saved = env["req"]("GET", "/assistant/conversations", "analyst").json()
    conversation = env["req"]("GET", f"/assistant/conversations/{saved[0]['id']}", "analyst").json()
    assert conversation["messages"][-1]["unverified"] == ["20"]


def test_a_result_without_values_is_pointed_out_to_the_model(env, monkeypatch):  # noqa: F811
    from openlakehouse import agent

    assert agent._no_values({"rows": []}) and agent._no_values({"rows": [[None, None]]})
    assert not agent._no_values({"rows": [[None, 0]]})
    monkeypatch.setattr(agent, "_no_values", lambda r: True)
    env["local"].script = [call("run_sql", {"sql": "SELECT 1 AS n"}), {"content": "There is no such data."}]
    env["turn"]("analyst", "Refunds?")
    assert "holds no values" in env["local"].requests[-1]["messages"][-1]["content"]
