"""Numbers an answer states without having looked them up (ADR-0067)."""

from __future__ import annotations

import pytest
from openlakehouse.grounding import check, not_looked_up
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


# Two sums of real grants, as USAspending.gov has them for 2024 and 2025.
GRANTS = '{"rows": [[2024, 1211428989367.64], [2025, 1244452327389.11]], "share": 0.535}'
SAID = "Grants were $1,211,428,989,367.64 in 2024 and $1,244,452,327,389.11 in 2025"


@pytest.mark.parametrize(
    ("more", "unknown", "wrong"),
    [
        (", $33,023,338,021.47 more.", [], []),
        (", about 33.02 billion more.", [], []),
        (", 2.73% more.", [], []),
        (", 2.72% more.", [], []),  # cut off
        (", 97.3% of it in the year before.", [], []),
        # What a small model answered on 2026-12-27
        (
            ", an increase of $32,973,338,021.47.",
            [],
            [("32,973,338,021.47", "1,244,452,327,389.11 - 1,211,428,989,367.64 = 33,023,338,021.47")],
        ),
        (
            ", 33.15 billion more.",
            [],
            [("33.15 billion", "1,244,452,327,389.11 - 1,211,428,989,367.64 = 33,023,338,021")],
        ),
        (", 3.61% more.", ["3.61%"], []),  # not close to anything
        (", 3% more.", ["3%"], []),  # too short to tell
    ],
)
def test_a_number_that_was_worked_out_is_worked_out_again(more, unknown, wrong):
    assert check(SAID + more, [GRANTS], used_tools=True) == (unknown, wrong)


def test_rounded_numbers_are_worked_out_from_the_exact_ones():
    said = "Grants were 1,211.4 billion, then 1,244.5 billion: {} billion more."
    assert check(said.format("33.02"), [GRANTS], used_tools=True) == ([], [])


# Canadians who drove into the USA: the years 2018, 2019 and 2024
DRIVERS = (
    '{"rows": [[2018, 54032652, 2.4458], [2019, 53084031, -1.7556], [2024, 46398443, 10.2395]], "note": "2018-2024"}'
)


@pytest.mark.parametrize(
    ("answer", "wrong"),
    [
        # What a small model answered on 2026-12-28: it cut the number off, and the minus too
        ("2019: +1.7%", [("+1.7%", "+1.7% is -1.7556 in the result, so it fell")]),
        ("2019: +1.76%, once more +1.76%", [("+1.76%", "+1.76% is -1.7556 in the result, so it fell")]),
        ("2019: -1.8%, 2018: +2.4%, 2024: +10.2%", []),
        ("It fell by 1.8%", []),
        ("From 2018 to 2024: +2024", []),
    ],
)
def test_a_fall_that_is_written_as_a_rise(answer, wrong):
    found = check(answer, [DRIVERS], used_tools=True)
    assert found.wrong == wrong and not (wrong and found.unknown)


def test_a_long_table_is_not_searched_for_sums():
    rows = [100 + 7 * i for i in range(13)]
    assert not_looked_up(f"{', '.join(map(str, rows))} and 7.07% more", [str(rows)], used_tools=True) == ["7.07%"]


def test_a_wrong_sum_is_corrected_even_after_the_model_got_stuck(env, monkeypatch):  # noqa: F811
    from openlakehouse import agent

    monkeypatch.setattr(agent, "_call", lambda *a: (GRANTS, True))
    again = call("run_sql", {"sql": "SELECT 1"})
    wrong, right = f"{SAID}, $32,973,338,021.47 more.", f"{SAID}, $33,023,338,021.47 more."
    env["local"].script = [again, again, again, again, {"content": wrong}, {"content": right}]
    out = env["turn"]("analyst", "How much more?").json()
    assert (out["answer"], out["unverified"]) == (right, [])
    assert "= 33,023,338,021.47" in env["local"].requests[-1]["messages"][-1]["content"]
    assert env["local"].requests[-1].get("tools")  # they stay at the last step (ADR-0227), and none is run
    assert [s["tool"] for s in out["steps"]] == ["run_sql"] * 4
    env["local"].script = [again, {"content": wrong}, {"content": wrong}]
    (left,) = env["turn"]("analyst", "How much more?").json()["unverified"]
    assert left.startswith("32,973,338,021.47 (correct: ") and left.endswith("= 33,023,338,021.47)")


def test_the_model_reads_numbers_without_digits_that_nobody_needs():
    from openlakehouse.agent import shorter

    found = {"rows": [[2018, 52.40354933605651, 1211428989367.6432, -0.00012345678, "1.23456789", None, True]]}
    assert shorter(found) == {"rows": [[2018, 52.4035, 1211428989367.64, -0.000123457, "1.23456789", None, True]]}
    assert shorter([float("inf")]) == [float("inf")]
