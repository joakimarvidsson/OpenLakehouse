"""A promised proposal is made, and distance_km is explained as a function (ADR-0224)."""

from __future__ import annotations

import pytest
from test_agent import call
from test_evals import model  # noqa: F401 — a scripted model


def run(role, question, *script):
    from openlakehouse import agent, evals
    from openlakehouse.security import Principal

    with evals.fake_tools(evals.Lake(places=True)):
        return agent.run(Principal("1", "u", role), [{"role": "user", "content": question}])


def test_a_promise_to_propose_is_followed_up(model, control_db):  # noqa: F811
    model.script.extend(
        [
            call("model_history", {"project": "sales", "model": "stg_orders"}),
            {"content": "Maria changed it. To undo this change, I'll propose a model edit with the previous SQL."},
            {"content": "I cannot do it."},
        ]
    )
    run("engineer", "Undo the last change to the SQL model stg_orders in sales.")
    assert not model.script
    assert "call the tool that proposes it" in model.requests[-1]["messages"][-1]["content"]


@pytest.mark.parametrize(
    "text, promises",
    [
        ("I'll propose a model edit with the previous SQL.", True),
        ("I will now propose it.", True),
        ("Let me propose this.", True),
        ("I will not propose anything.", False),
        ("The committee will propose a budget.", False),
    ],
)
def test_what_counts_as_a_promise(text, promises):
    from openlakehouse import agent

    assert bool(agent.OFFER.search(text)) is promises


def test_a_distance_that_is_used_as_a_column(model, control_db):  # noqa: F811
    sql = (
        "SELECT s.name, distance_km FROM lakehouse.gld_air.dim_station s "
        "JOIN lakehouse.gld_flights.dim_airport a ON s.city = a.city ORDER BY distance_km"
    )
    model.script.extend([call("run_sql", {"sql": sql}), {"content": "I do not know."}])
    run("analyst", "Which station is closest to the airport of Salt Lake City?")
    told = str(model.requests[-1]["messages"])
    assert "distance_km is a function and not a column" in told
    assert "distance_km(s.latitude, s.longitude, a.latitude, a.longitude) AS km" in told and "CROSS JOIN" in told


def test_a_count_that_is_taken_for_a_yes_or_no(model, control_db):  # noqa: F811 — ADR-0225
    """bonsai-2:9b wrote exploited = 1, found no rows, and said that no flaw of 2025 was used in attacks."""
    from openlakehouse import agent, evals
    from openlakehouse.security import Principal

    table = "lakehouse.gld_vulnerabilities.fct_maker_year"
    sql = f"SELECT maker, count(*) AS n FROM {table} WHERE year = 2025 AND exploited = 1 GROUP BY maker"
    question = "Which three makers had the most security flaws of 2025 that are used in attacks?"

    def told(sql: str, question: str = question) -> str:
        with evals.fake_tools(evals.Lake(attacked=True)):
            return agent._call(Principal("1", "u", "analyst"), "run_sql", {"sql": sql}, agent.Turn(), question)[0]

    text = told(sql)
    assert "exploited is a count that goes up to " in text and "Leave out exploited = 1" in text
    assert "sum(exploited)" in text and "no such data" not in text
    # With rows it is as wrong, and nothing would say so.
    text = told(sql.replace("= 1 ", "= 1 OR maker = 'apple' "))
    assert "Do not answer from this result yet: exploited is a count" in text
    assert "is a count" not in told(sql.replace("exploited = 1", "exploited > 0"))
    assert "is a count" not in told(sql, "Which makers had exactly one flaw used in attacks?")
    assert "is a count" not in told(sql.replace("exploited = 1", "year = 1"))
    assert "is a count" not in told("SELEC")


def test_money_does_not_say_how_many(model, control_db):  # noqa: F811 — ADR-0226
    """bonsai-2:9b answered "How many orders did we get?" with a net revenue of 15.5 EUR."""
    from openlakehouse import agent, evals
    from openlakehouse.security import Principal

    def told(question: str) -> str:
        with evals.fake_tools(evals.Lake(metrics=True)):
            args = {"metric": "net_revenue"}
            return agent._call(Principal("1", "u", "analyst"), "query_metric", args, agent.Turn(), question)[0]

    assert "This does not say how many: net_revenue is in EUR" in told("How many orders did we get in total?")
    assert "does not say how many" not in told("How many euros did we earn?")
    assert "does not say how many" not in told("What is our net revenue?")
    assert agent._not_a_count("How many visits?", {"metric": "visits", "unit": "visits"}) == ""


def test_a_count_does_not_keep_the_filter_of_a_metric(model, control_db):  # noqa: F811 — ADR-0234
    """bonsai-2:9b then counted the orders with amount > 5, which only net revenue leaves out, and said 2 of 3."""
    from openlakehouse import agent, evals
    from openlakehouse.security import Principal

    table, p = "lakehouse.gld_sales.fct_orders", Principal("1", "u", "analyst")

    def told(sql: str, question: str = "How many orders did we get in total?") -> str:
        turn = agent.Turn()
        with evals.fake_tools(evals.Lake(metrics=True)):
            agent._call(p, "query_metric", {"metric": "net_revenue"}, turn, question)
            return agent._call(p, "run_sql", {"sql": sql}, turn, question)[0]

    wrong = "belongs to the metric net_revenue"
    text = told(f"SELECT count(*) AS n FROM {table} WHERE amount > 5")
    assert wrong in text and text.rstrip(".").endswith(f"the whole query is: SELECT COUNT(*) AS n FROM {table}")
    text = told(f"SELECT count(*) AS n FROM {table} AS o WHERE o.amount > 5 AND o.customer = 'ann'")
    assert wrong in text and text.rstrip(".").endswith("WHERE o.customer = 'ann'")
    assert wrong not in told(f"SELECT count(*) AS n FROM {table}")
    assert wrong not in told(f"SELECT count(*) AS n FROM {table} WHERE amount > 7")
    assert wrong not in told(f"SELECT count(*) AS n FROM {table} WHERE amount > 5", "How many orders are above 5?")


def test_a_key_gets_the_name_beside_it(model, control_db):  # noqa: F811 — ADR-0234
    """bonsai-2:9b answered with microsoft, apple and google, the keys of the makers."""
    from openlakehouse import agent, evals
    from openlakehouse.security import Principal

    def told(columns: str) -> str:
        sql = f"SELECT {columns}, exploited FROM lakehouse.gld_vulnerabilities.fct_maker_year WHERE year = 2025"
        with evals.fake_tools(evals.Lake(attacked=True)):
            return agent._call(Principal("1", "u", "analyst"), "run_sql", {"sql": sql}, agent.Turn())[0]

    text = told("maker")
    assert "Answer with these names" in text and "microsoft = Microsoft" in text
    assert "maker: " in text and "who: " in told("maker AS who")
    assert "Answer with these names" not in told("maker, maker_name")
