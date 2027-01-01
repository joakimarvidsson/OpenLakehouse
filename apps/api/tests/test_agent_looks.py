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


def test_a_no_after_reading_another_table_is_asked_to_read_the_best_ones(ask):
    # Asked what a state is best at, it read a list of states five times and said that there is no data (ADR-0239).
    question = "Who are the customers?"
    other = call("run_sql", {"sql": "SELECT 1 AS one"})
    no = {"content": "The available tables don't contain comprehensive data about that."}
    for wrong_trail in ([other], [other] * 4):  # the second is sent to answer because it goes round in circles
        turn, told = ask(question, *wrong_trail, no, {"content": "They are in dim_customers."})
        assert turn.answer.startswith("They are in dim_customers.")
        assert turn.steps[-1] == {"tool": "find_tables", "arguments": {"query": question}, "ok": True}
        assert "You did not read these tables" in told and "dim_customers" in told


def test_a_no_after_reading_the_best_table_stands(ask):
    read = call("run_sql", {"sql": "SELECT * FROM lakehouse.gld_sales.dim_customers"})
    turn, told = ask("Who are the customers?", read, {"content": "The table does not have their names."})
    assert turn.answer.startswith("The table does not have") and "did not read" not in told


def test_an_answer_that_only_says_what_to_query_next_is_sent_to_do_it(ask):
    # Asked how much one needs to be in the richest 1%, it read the names of the groups four times, and then said that
    # it would need to query the fact tables (ADR-0249).
    question = "Who are the customers?"
    names = call("run_sql", {"sql": "SELECT 1 FROM lakehouse.gld_sales.dim_customers"})
    later = {"content": "To find them, I would need to query fct_orders, which I haven't yet queried."}
    for trail in ([names], [names] * 4):
        turn, told = ask(question, *trail, later, {"content": "They are Ada and Bo."})
        assert turn.answer.startswith("They are Ada and Bo.") and "instead of my answer" in told
        assert f"then answer: {question}" in told
    turn, told = ask(question, names, later, later)  # once
    assert "instead of my answer" in told and turn.answer.startswith("To find them")


@pytest.mark.parametrize(
    "text, puts_off",
    [
        ("I would need to query the fact tables.", True),
        ("This is in fct_group, which I haven’t yet queried.", True),
        ("The amounts have not been checked yet.", True),
        ("You need 13.9 million dollars.", False),
        ("You would need to earn 700,000 dollars a year.", False),
    ],
)
def test_what_counts_as_put_off(text, puts_off):
    from openlakehouse import agent

    assert bool(agent.PUT_OFF.search(text)) is puts_off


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


def test_an_answer_that_leaves_out_the_newest_year_is_asked_again(ask):
    # On the real tables it said "in 2023, 42 million", and the first rows of its result were 2025 and 2024 (ADR-0252)
    question = "Do fewer people live there than before?"
    years = call(
        "run_sql",
        {
            "sql": "SELECT * FROM (VALUES (2025, 36), (2024, 46), (2023, 42), (2022, 27)) t(year, people) "
            "ORDER BY year DESC"
        },
    )
    old, new = {"content": "In 2022 there were 27, in 2023 42."}, {"content": "Yes: 36 in 2025, after 46 in 2024."}
    turn, told = ask(question, years, old, new)
    assert turn.answer.startswith("Yes: 36 in 2025") and "year = 2025, people = 36" in told
    turn, _ = ask(question, years, old, old)  # once
    assert turn.answer.startswith("In 2022")
    # The model stays with the old year, as on the border figures: the reader gets the new ones in a note.
    assert "the result goes on until 2025: year = 2025, people = 36" in turn.answer
    turn, told = ask(question, years, new)
    assert "Note from OpenLakehouse" not in turn.answer
    assert "Look at the result again" not in told
    # The user has not seen the first answer, and does not need an excuse for it (ADR-0252)
    sorry = {"content": "You're right - I made an error. Let me recalculate it properly.\n\nYes: 36 in 2025."}
    assert ask(question, years, old, sorry)[0].answer.startswith("Yes: 36")
    assert ask(question, years, {"content": "I apologize for that. 36 in 2025."})[0].answer.startswith("I apologize")


@pytest.mark.parametrize(
    "text, kept",
    [
        ("You're right. 5 million.", "5 million."),
        ("I apologize for the confusion! Here is the table: a", "Here is the table: a"),
        ("Thank you for pointing that out. My mistake.\nIt fell by 2.5%.", "It fell by 2.5%."),
        ("You are right that fewer people came. It was 5.", "You are right that fewer people came. It was 5."),
        ("Sorry, there is no such data. Load it first.", "Sorry, there is no such data. Load it first."),
        ("I made an error. ", "I made an error. "),
        ("Yes, fewer people came.", "Yes, fewer people came."),
    ],
)
def test_what_counts_as_an_excuse(text, kept):
    from openlakehouse import agent

    assert agent.without_sorry(text) == kept
