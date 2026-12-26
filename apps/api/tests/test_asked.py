"""Whether a query answers what was asked (ADR-0151)."""

from __future__ import annotations

import pytest
from openlakehouse import asked

FACT, DIM = "lakehouse.gld_h.fct_country_month", "lakehouse.gld_h.dim_country"
TABLES = {
    "fct_country_month": [
        {"name": "country_code", "type": "string", "doc": "Joins to dim_country"},
        {"name": "month_end", "type": "date", "doc": "Last day of the month"},
        {"name": "held_usd", "type": "double", "doc": "What it holds"},
        {"name": "bought_usd", "type": "double", "doc": "Bought minus sold, below zero when it sold more"},
        {"name": "held_change_1y_usd", "type": "double", "doc": "Change in a year"},
        {"name": "deposits_usd", "type": "double", "doc": "At the end of the month. Never add months"},
        {"name": "fiscal_year", "type": "int", "doc": "Ends in September"},
    ],
    "dim_country": [
        {"name": "country_code", "type": "string", "doc": ""},
        {"name": "country_name", "type": "string", "doc": None},
        {"name": "first_month", "type": "date", "doc": ""},
    ],
}
SOLD = "Which three countries sold the most US government debt over the last year, and how much?"
JOIN = f"FROM {FACT} f JOIN {DIM} c ON f.country_code = c.country_code"
RECENT = f"WHERE f.month_end > (SELECT max(month_end) FROM {FACT}) - INTERVAL 1 YEAR"


def missed(question: str, sql: str) -> str:
    return asked.missed(question, sql, lambda ns, table: TABLES[table])


def test_what_the_open_model_wrote_is_wrong_twice():
    """The first answer of bonsai-2:9b on the full tables: the biggest buyers of all years."""
    text = missed(
        SOLD,
        f"SELECT c.country_name, SUM(f.bought_usd) AS total_sold {JOIN} GROUP BY 1 ORDER BY total_sold DESC LIMIT 3",
    )
    assert f"month_end > (SELECT max(month_end) FROM {FACT}) - INTERVAL 1 YEAR" in text
    assert "bought_usd is below zero" in text and "ASC" in text


@pytest.mark.parametrize(
    "question, sql",
    [
        (SOLD, f"SELECT c.country_name, sum(f.bought_usd) AS s {JOIN} {RECENT} GROUP BY 1 ORDER BY s LIMIT 3"),
        (SOLD, f"SELECT c.country_name, abs(sum(f.bought_usd)) AS s {JOIN} {RECENT} GROUP BY 1 ORDER BY 2 DESC"),
        # The year is in the figure itself.
        ("Who bought the most in the last year?", f"SELECT country_code FROM {FACT} ORDER BY held_change_1y_usd DESC"),
        ("Who bought the most?", f"SELECT country_code, sum(bought_usd) AS b FROM {FACT} GROUP BY 1 ORDER BY 2 DESC"),
        ("What was the demand at the last auction?", f"SELECT sum(held_usd) FROM {FACT}"),
        ("Which countries hold most in the last year?", f"SELECT country_code FROM {DIM} WHERE first_month IS NULL"),
        (SOLD, "SELECT FROM WHERE ("),
    ],
)
def test_a_query_that_answers_the_question_has_no_note(question, sql):
    assert missed(question, sql) == ""


@pytest.mark.parametrize(
    "words, interval",
    [
        ("last twelve months", "12 MONTH"),
        ("past 5 years", "5 YEAR"),
        ("last week", "1 WEEK"),
        ("past quarter", "1 QUARTER"),
    ],
)
def test_periods(words, interval):
    text = missed(f"How much was bought in the {words}?", f"SELECT sum(bought_usd) FROM {FACT}")
    assert f"INTERVAL {interval}" in text and words.split(" ", 1)[1].split()[-1].rstrip("s") in text


def test_the_order_can_be_a_number_or_the_figure_itself():
    for by in ("2", "sum(bought_usd)", "b"):
        sql = f"SELECT country_code, sum(bought_usd) AS b FROM {FACT} GROUP BY 1 ORDER BY {by} DESC"
        assert "put the lowest first" in missed("Who sold the most?", sql)


NEWEST = f"(SELECT max(month_end) FROM {FACT})"


@pytest.mark.parametrize(
    "sql, column",
    [
        # The answer of bonsai-2:9b about customs duties: 1.3 trillion dollars more, instead of 90 billion less.
        (f"SELECT sum(held_change_1y_usd) FROM {FACT} WHERE month_end >= '2025-12-01'", "held_change_1y_usd"),
        (f"SELECT country_code, sum(deposits_usd) FROM {FACT} GROUP BY 1", "deposits_usd"),
        (f"SELECT sum(deposits_usd) FROM {FACT} WHERE fiscal_year = 2026", "deposits_usd"),
        (f"SELECT max(month_end), sum(deposits_usd) FROM {FACT}", "deposits_usd"),
        (f"SELECT sum(deposits_usd) FROM {FACT} WHERE month_end > {NEWEST} - INTERVAL 1 YEAR", "deposits_usd"),
    ],
)
def test_figures_of_a_whole_year_are_not_added_up(sql, column):
    text = missed("How much is it, and is that more than a year before?", sql)
    assert (
        text.startswith(f"{column} must not be added up") and f"month_end = (SELECT max(month_end) FROM {FACT})" in text
    )


@pytest.mark.parametrize(
    "sql",
    [
        f"SELECT sum(deposits_usd) FROM {FACT} WHERE month_end = {NEWEST}",
        f"SELECT sum(deposits_usd) FROM {FACT} WHERE month_end >= {NEWEST}",
        f"SELECT sum(deposits_usd) FROM {FACT} WHERE month_end IN (DATE '2026-11-30')",
        f"SELECT month_end, sum(held_change_1y_usd) FROM {FACT} GROUP BY 1",
        f"SELECT sum(bought_usd) FROM {FACT}",
        f"SELECT max(deposits_usd) FROM {FACT}",
    ],
)
def test_figures_of_one_month_can_be_added_up(sql):
    assert missed("How much is it?", sql) == ""
