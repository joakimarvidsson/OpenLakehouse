"""The assistant does not say that there is no data before it looked (ADR-0222)."""

from __future__ import annotations

import pytest
from test_agent import call
from test_evals import model  # noqa: F401 — a scripted model

NO_SPORTS = "I don't have access to sports data or information about national football teams through my tools."


@pytest.fixture()
def ask(model, control_db):  # noqa: F811
    from openlakehouse import agent, evals
    from openlakehouse.security import Principal

    def ask(question, *script, **kw):
        model.script.extend(script)
        with evals.fake_tools(evals.Lake()):
            turn = agent.run(Principal("1", "u", "analyst"), [{"role": "user", "content": question}], **kw)
        assert not model.script
        return turn, str(model.requests[-1]["messages"])

    return ask


def test_it_is_shown_the_tables_when_it_says_no_without_a_look(ask):
    turn, told = ask("Who are the customers?", {"content": NO_SPORTS}, {"content": "They are in dim_customers."})
    assert turn.answer.startswith("They are in dim_customers.")
    assert turn.steps == [{"tool": "find_tables", "arguments": {"query": "Who are the customers?"}, "ok": True}]
    assert "You answered without a look" in told and "dim_customers" in told


def test_a_second_no_stands(ask):
    turn, _ = ask("Who won the match?", {"content": NO_SPORTS}, {"content": "There is no such data."})
    assert turn.answer.startswith("There is no such data.") and len(turn.steps) == 1


def test_after_a_look_and_for_other_answers_nothing_is_added(ask):
    looked = call("find_tables", {"query": "football"})
    turn, told = ask("Who won the match?", looked, {"content": NO_SPORTS})
    assert len(turn.steps) == 1 and "without a look" not in told
    turn, told = ask("Hello", {"content": "Hello! What would you like to know?"})
    assert not turn.steps and "without a look" not in told


@pytest.mark.parametrize(
    "text, denies",
    [
        (NO_SPORTS, True),
        ("Sorry, I can’t access that.", True),
        ("There are no tables about football.", True),
        ("This is outside of my capabilities.", True),
        ("Medallion means three layers: bronze, silver and gold.", False),
        ("Which team do you mean?", False),
    ],
)
def test_what_counts_as_a_no(text, denies):
    from openlakehouse import agent

    assert bool(agent.DENIES.search(text)) is denies
