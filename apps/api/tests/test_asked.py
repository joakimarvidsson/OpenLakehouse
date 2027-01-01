"""Whether a query answers what was asked (ADR-0151)."""

from __future__ import annotations

import duckdb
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


# Private offerings by state and month (ADR-0196), as bonsai-2:9b asked for them on the full tables.
STATES = "lakehouse.gld_offerings.fct_state_month"
WHO = "Companies or Funds. Funds collect money to invest it, so never add up the two"
OFFERINGS = [
    {"name": "month_end", "type": "date", "doc": "Last day of the month"},
    {"name": "state", "type": "string", "doc": "Name of the US state"},
    {"name": "who", "type": "string", "doc": WHO},
    {"name": "raised_usd", "type": "double", "doc": "New money of new offerings"},
]
RAISED = "In which three US states did new offerings of companies raise the most private money, and how much?"


def of_offerings(question: str, sql: str, columns=OFFERINGS) -> str:
    return asked.missed(question, sql, lambda ns, table: columns)


def test_a_ranking_of_names_that_the_model_chose_and_kinds_that_stay_apart():  # ADR-0199
    text = of_offerings(
        RAISED,
        f"SELECT state, SUM(raised_usd) AS total FROM {STATES} WHERE state IN ('California', 'Texas', 'New York', "
        "'Florida') GROUP BY state ORDER BY total DESC LIMIT 3",
    )
    assert "California, Texas, New York" in text and "Take this condition out" in text
    assert "mixes its rows. The question is about Companies. Add: who = 'Companies'" in text
    whole = text.split("the whole query is: ")[1]
    assert whole == (
        f"SELECT state, SUM(raised_usd) AS total FROM {STATES} WHERE who = 'Companies' "
        "GROUP BY state ORDER BY total DESC LIMIT 3"
    )
    assert of_offerings(RAISED, whole) == ""


def test_the_whole_query_with_all_that_was_missing():  # ADR-0201
    question = RAISED.replace("private money", "private money in the last 12 months")
    names = "state IN ('California', 'Texas', 'New York')"
    ask = f"SELECT state, SUM(raised_usd) FROM {STATES} WHERE {{}} GROUP BY 1 ORDER BY 2 DESC LIMIT 3"
    for where in (names, f"{names} AND raised_usd > 0", f"raised_usd > 0 AND {names}"):
        whole = of_offerings(question, ask.format(where)).split("the whole query is: ")[1]
        assert "INTERVAL '12' MONTH" in whole and "who = 'Companies'" in whole and "California" not in whole
        assert ("raised_usd > 0" in whole) == ("raised_usd > 0" in where)
        assert of_offerings(question, whole) == ""
    # Where it is not clear, only the notes: another table, a list that is one of two choices, and nothing to add.
    two = f"SELECT state, SUM(raised_usd) FROM {STATES} JOIN lakehouse.gld_x.dim_y USING (state) GROUP BY 1"
    either = ask.format(f"raised_usd > 0 OR {names}")
    neither = f"SELECT state, SUM(raised_usd) FROM {STATES} GROUP BY 1"
    for q, sql in ((question, two), (question, either), ("How much was raised by state?", neither)):
        text = of_offerings(q, sql)
        assert text and "whole query" not in text


@pytest.mark.parametrize(
    "question, sql",
    [
        (
            RAISED,
            f"SELECT state, sum(raised_usd) AS s FROM {STATES} WHERE who = 'Companies' GROUP BY 1 ORDER BY 2 DESC",
        ),
        (RAISED, f"SELECT state, who, sum(raised_usd) AS s FROM {STATES} GROUP BY 1, 2 ORDER BY 3 DESC"),
        # The question names the states.
        (
            "Which of California, Texas and Florida raised the most for companies?",
            f"SELECT state, sum(raised_usd) FROM {STATES} WHERE who = 'Companies' "
            "AND state IN ('California', 'Texas', 'Florida') GROUP BY 1 ORDER BY 2 DESC",
        ),
        # Nothing is ranked by the list, or it leaves some out.
        (RAISED, f"SELECT sum(raised_usd) FROM {STATES} WHERE who = 'Companies' AND state IN ('Ohio', 'Iowa', 'Utah')"),
        (
            RAISED,
            f"SELECT state, sum(raised_usd) FROM {STATES} WHERE who = 'Companies' "
            "AND state NOT IN ('Guam', 'Ohio', 'Iowa') GROUP BY 1 ORDER BY 2 DESC",
        ),
        # Rows as they are
        ("Show some rows", f"SELECT * FROM {STATES} LIMIT 5"),
    ],
)
def test_a_query_that_ranks_all_and_keeps_kinds_apart_has_no_note(question, sql):
    assert of_offerings(question, sql) == ""


@pytest.mark.parametrize(
    "question, hint",
    [
        ("How much did funds raise?", "who = 'Funds'"),
        ("How much did a company raise on average?", "who = 'Companies'"),
        ("How much was raised?", "Add a condition on who, or group by it"),
        ("How much did funds and companies raise?", "Add a condition on who, or group by it"),
    ],
)
def test_the_question_says_which_kind(question, hint):
    assert hint in of_offerings(question, f"SELECT sum(raised_usd) FROM {STATES}")


def test_a_ranking_over_places_of_several_kinds():
    kind = {"name": "kind", "type": "string", "doc": "country, state or metro (a city). Filter on it before you rank"}
    columns = [{"name": "place", "type": "string", "doc": ""}, kind, {"name": "price", "type": "double", "doc": ""}]
    ranked = f"SELECT place, price FROM {STATES} ORDER BY price DESC LIMIT 5"
    assert "kind = 'metro'" in of_offerings("Which metro has the highest price?", ranked, columns)
    one = f"SELECT place, price FROM {STATES} WHERE place = 'Ohio' ORDER BY price DESC LIMIT 5"
    assert of_offerings("What was the highest price in Ohio?", one, columns) == ""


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


BUDGET = "lakehouse.gld_budget.fct_budget_month"
BUDGET_COLUMNS = ["month_end", "line_key", "amount_usd", "last_12m_usd", "change_1y_usd"]


def budget(sql: str, columns: list[str]) -> str:
    return asked.missed("How much more was it?", sql, lambda ns, t: [{"name": c, "type": "double"} for c in columns])


def test_twelve_months_are_not_set_against_one():
    """bonsai-2:9b took amount_usd, one month, for the twelve months before: 130 billion dollars less, not 93."""
    sql = f"SELECT (last_12m_usd - amount_usd) / last_12m_usd * 100 FROM {BUDGET}"
    text = budget(sql, BUDGET_COLUMNS)
    assert "last_12m_usd covers 12m and each row of amount_usd one period" in text
    assert text.endswith("change_1y_usd is the change of last_12m_usd since a year before: use that")
    assert budget(sql, BUDGET_COLUMNS[:-1]).endswith("Compare last_12m_usd with last_12m_usd of an earlier row")
    assert "covers 12m" in budget(f"SELECT b.amount_usd - b.last_12m_usd FROM {BUDGET} b", BUDGET_COLUMNS)


@pytest.mark.parametrize(
    "what",
    [
        "a.last_12m_usd - b.last_12m_usd",
        "a.last_12m_usd - a.change_1y_usd",  # the year before
        "a.amount_usd / a.last_12m_usd",  # the share of this month
        "max(a.last_12m_usd) - sum(b.amount_usd)",  # the months are added up
    ],
)
def test_what_covers_the_same_time_can_be_compared(what):
    assert budget(f"SELECT {what} FROM {BUDGET} a JOIN {BUDGET} b USING (line_key)", BUDGET_COLUMNS) == ""


YEARS = "lakehouse.gld_g.fct_agency_year"
YEAR_COLUMNS = [
    {"name": "agency_code", "type": "string"},
    {"name": "fiscal_year", "type": "int"},
    {"name": "amount_usd", "type": "double"},
    {"name": "is_complete", "type": "boolean"},
]


def unfinished(sql: str, rows: list[list], columns: list[dict] = YEAR_COLUMNS) -> str:
    return asked.unfinished(sql, {"rows": rows}, lambda ns, t: columns, lambda q: [[2026]])


@pytest.mark.parametrize(
    ("sql", "rows"),
    [
        (f"SELECT fiscal_year, sum(amount_usd) FROM {YEARS} GROUP BY 1", [[2025, 9.0], [2026, 2.0]]),
        (f"SELECT sum(amount_usd) FROM {YEARS} WHERE fiscal_year = 2026", [[2.0]]),
        (f"SELECT sum(amount_usd) FROM {YEARS} WHERE fiscal_year = (SELECT max(fiscal_year) FROM {YEARS})", [[2.0]]),
    ],
)
def test_a_period_that_is_not_published_in_whole(sql, rows):  # ADR-0167
    assert "fiscal_year 2026 is not published in whole" in unfinished(sql, rows)


@pytest.mark.parametrize(
    ("sql", "rows"),
    [
        (f"SELECT fiscal_year, sum(amount_usd) FROM {YEARS} WHERE is_complete GROUP BY 1", [[2025, 9.0]]),
        (f"SELECT fiscal_year, is_complete, amount_usd FROM {YEARS}", [[2026, False, 2.0]]),
        (f"SELECT sum(amount_usd) FROM {YEARS} WHERE fiscal_year = 2025", [[9.0]]),
        (f"SELECT fiscal_year, amount_usd FROM {YEARS} WHERE fiscal_year < 2026", [[2025, 9.0]]),
        ("SELECT 1", [[1]]),
        ("SELEC", []),
    ],
)
def test_a_query_of_whole_periods_has_no_note(sql, rows):
    assert unfinished(sql, rows) == ""


def test_a_table_that_does_not_say_what_is_complete_is_not_asked():
    def run(q: str) -> list:
        raise AssertionError(q)

    sql = f"SELECT fiscal_year FROM {YEARS}"
    assert asked.unfinished(sql, {"rows": [[2026]]}, lambda ns, t: YEAR_COLUMNS[:3], run) == ""


PROGRAMS = "lakehouse.gld_c.fct_usa_program"
PROGRAM_COLUMNS = [
    {"name": "program_code", "type": "string"},
    {"name": "degree", "type": "string"},
    {"name": "program", "type": "string"},
    {"name": "year", "type": "int"},
    {"name": "earnings_4y_usd", "type": "long"},
]
BEST = f"SELECT degree, earnings_4y_usd FROM {PROGRAMS} WHERE degree = 'bachelor' ORDER BY 2 DESC LIMIT 3"


def alike(sql: str, columns: list[str], rows: list[list]) -> str:
    return asked.alike(
        sql, {"columns": [{"name": c} for c in columns], "rows": rows}, lambda ns, table: PROGRAM_COLUMNS
    )


def test_rows_that_cannot_be_told_apart():
    """What bonsai-2:9b wrote for the three degrees that pay the most. It answered that there is only one degree."""
    text = alike(
        BEST, ["degree", "earnings_4y_usd"], [["bachelor", 116539], ["bachelor", 109015], ["bachelor", 107009]]
    )
    assert "same degree" in text and text.endswith("tells them apart, too: program_code, program, year")


@pytest.mark.parametrize(
    "sql, columns, rows",
    [
        # Each row has a name of its own, or a year.
        (BEST, ["program", "earnings_4y_usd"], [["Pharmacy", 116539], ["Computer Science", 107009]]),
        (BEST, ["degree", "year", "earnings_4y_usd"], [["bachelor", 2023, 1], ["bachelor", 2024, 2]]),
        # One row, only numbers, or rows that are the same.
        (BEST, ["degree", "earnings_4y_usd"], [["bachelor", 116539]]),
        (BEST, ["earnings_4y_usd"], [[116539], [109015]]),
        (BEST, ["degree", "earnings_4y_usd"], [["bachelor", 5], ["bachelor", 5]]),
        # Everything was selected, or the query cannot be read.
        (f"SELECT * FROM {PROGRAMS}", ["degree", "earnings_4y_usd"], [["bachelor", 1], ["bachelor", 2]]),
        ("SELECT FROM WHERE (", ["degree", "earnings_4y_usd"], [["bachelor", 1], ["bachelor", 2]]),
    ],
)
def test_rows_that_say_what_they_are_about_have_no_note(sql, columns, rows):
    assert alike(sql, columns, rows) == ""


def test_a_table_without_another_name_has_no_note():
    rows = {"columns": [{"name": "degree"}, {"name": "x"}], "rows": [["bachelor", 1], ["bachelor", 2]]}
    assert asked.alike(BEST, rows, lambda ns, table: [{"name": "degree", "type": "string"}]) == ""


NAMES = {"51.20": "Pharmacy", "14.09": "Computer Engineering", "11.07": "Computer Science"}
ABOUT = {
    "fct_usa_program": {
        "schema": PROGRAM_COLUMNS,
        "joins": [
            {
                "column": "program_code",
                "table": "gld_colleges.dim_program",
                "table_column": "program_code",
                "matches": "one",
            },
            {
                "column": "program_code",
                "table": "gld_colleges.fct_other",
                "table_column": "program_code",
                "matches": "many",
            },
        ],
    },
    "dim_program": {
        "schema": [{"name": c, "type": "string"} for c in ("program_code", "field_code", "field", "program")]
    },
}


def meanings(sql: str, columns: list[str], rows: list[list], asks: list[str] | None = None) -> str:
    def run(query: str) -> list[list]:
        if asks is not None:
            asks.append(query)
        return [[c, n] for c, n in NAMES.items() if f"'{c}'" in query]

    result = {"columns": [{"name": c} for c in columns], "rows": rows}
    return asked.meanings(sql, result, lambda ns, table: ABOUT.get(table, {}), run)


def test_codes_get_the_names_of_their_dimension():
    asks: list[str] = []
    rows = [["51.20", 116539], ["14.09", 109015], ["51.20", 1], ["99.99", 2]]
    text = meanings(f"SELECT program_code, earnings_4y_usd FROM {PROGRAMS}", ["program_code", "x"], rows, asks)
    assert text == "program_code: 51.20 = Pharmacy; 14.09 = Computer Engineering"  # an unknown code is left out
    assert len(asks) == 1 and '"lakehouse"."gld_colleges"."dim_program"' in asks[0]
    # A code with another name is still a code, and a quote in a value stays in it.
    sql = f"SELECT program_code AS program, earnings_4y_usd FROM {PROGRAMS}"
    assert meanings(sql, ["program", "x"], [["11.07", 1], ["it's", 2]], asks) == "program: 11.07 = Computer Science"
    assert "'it''s'" in asks[-1]


@pytest.mark.parametrize(
    "sql, columns, rows",
    [
        (f"SELECT program_code FROM {PROGRAMS}", ["program_code"], []),
        (f"SELECT program_code, program FROM {PROGRAMS}", ["program_code", "program"], [["51.20", "Pharmacy"]]),
        (f"SELECT degree FROM {PROGRAMS}", ["degree"], [["bachelor"]]),
        ("SELECT FROM WHERE (", ["program_code"], [["51.20"]]),
        (
            f"SELECT f.program_code FROM {PROGRAMS} f JOIN lakehouse.gld_colleges.dim_program p USING (program_code)",
            ["program_code"],
            [["51.20"]],
        ),
    ],
)
def test_rows_with_names_or_without_codes_get_none(sql, columns, rows):
    assert meanings(sql, columns, rows) == ""


@pytest.mark.parametrize(
    "table, key, columns, name",
    [
        ("dim_country", "country_code", ["country_code", "iso2", "country_name"], "country_name"),
        ("dim_budget_line", "line_key", ["line_key", "side", "line"], "line"),
        ("dim_company", "uei", ["uei", "registered_name", "company"], "company"),
        ("dim_indicator", "indicator", ["indicator", "topic", "title"], "title"),
        ("dim_location", "location_id", ["location_id", "name", "city"], "name"),
        ("dim_maturity", "maturity_key", ["maturity_key", "curve"], None),  # that is no name of the maturity
    ],
)
def test_the_name_of_a_code_is_found(table, key, columns, name):
    assert asked._name_column(table, key, [{"name": c, "type": "string"} for c in columns]) == name


def ends_early(question: str, sql: str, last: str | None = "2026-09-30") -> str:
    """With a table whose last day is ``last``, on 27 December 2026."""

    def run(q: str) -> list[list]:
        con = duckdb.connect()
        con.execute("ATTACH ':memory:' AS lakehouse; CREATE SCHEMA lakehouse.gld_h")
        con.execute(f"CREATE TABLE {FACT} (country_code TEXT, month_end DATE)")
        con.execute(f"INSERT INTO {FACT} VALUES ('SE', '2020-01-31'), ('SE', ?)", [last])
        return [list(r) for r in con.sql(q.replace("CURRENT_DATE", "DATE '2026-12-27'")).fetchall()]

    return asked.ends_early(question, sql, lambda ns, table: TABLES[table], run)


@pytest.mark.parametrize(
    "condition",
    [
        "month_end >= '2025-12-27'",
        "month_end > CURRENT_DATE - INTERVAL 1 YEAR",
        "DATE '2025-12-27' <= month_end AND held_usd > 0",
    ],
)
def test_a_last_year_that_the_data_does_not_have_to_its_end(condition):  # ADR-0205
    """bonsai-2:9b counted the last year from today, in data that ended three months before, and did not say so."""
    sql = f"SELECT country_code, sum(held_usd) FROM {FACT} WHERE {condition} GROUP BY 1"
    text = ends_early("Which countries held most in the last year?", sql)
    assert "ends on 2026-09-30, so this query has 277 days and not the last year" in text
    whole = text.split("the whole query is: ")[1]
    assert f"month_end > (SELECT MAX(month_end) FROM {FACT}) - INTERVAL '1' YEAR" in whole
    assert (
        "2025-12-27" not in whole
        and "CURRENT_DATE" not in whole
        and ("held_usd > 0" in condition) == ("held_usd > 0" in whole)
    )
    assert ends_early("Which countries held most in the last year?", whole) == ""


@pytest.mark.parametrize(
    ("question", "sql", "last"),
    [
        # Up to a few days ago, the whole of the year before, no period, no such column, and no rows
        ("in the last year", f"SELECT 1 FROM {FACT} WHERE month_end >= '2025-12-27'", "2026-12-20"),
        (
            "in the last year",
            f"SELECT 1 FROM {FACT} WHERE month_end >= '2025-01-01' AND month_end < '2026-01-01'",
            None,
        ),
        ("since Christmas", f"SELECT 1 FROM {FACT} WHERE month_end >= '2025-12-27'", "2026-09-30"),
        ("in the last year", f"SELECT 1 FROM {FACT} WHERE held_usd > 5", "2026-09-30"),
        (
            "in the last year",
            f"SELECT 1 FROM {FACT} WHERE month_end > (SELECT max(first_month) FROM {DIM})",
            "2026-09-30",
        ),
        ("in the last year", "SELEC", "2026-09-30"),
    ],
)
def test_a_period_that_the_data_has_gets_no_note(question, sql, last):
    assert ends_early(question, sql, last or "2026-11-30") == ""


def test_a_period_from_a_day_that_the_model_made_up():  # ADR-0224
    """bonsai-2:9b took 12 months off a day that was a year before the end already, and gave the sum of two years."""
    sql = f"SELECT 1 FROM {FACT} WHERE month_end >= CAST('2025-09-30' AS DATE) - INTERVAL '12 months'"
    question = "Who held most in the last 12 months?"
    text = ends_early(question, sql)
    assert "this query has 730 days and not the last 12 months" in text and "INTERVAL 12 MONTH." in text
    assert ends_early(question, text.split("the whole query is: ")[1]) == ""
    # A comparison needs the time before, an end can make it right, and a table with days to come has no last day yet.
    assert ends_early("How much more than before was held in the last 12 months?", sql) == ""
    assert ends_early(question, f"{sql} AND month_end < '2025-09-30'") == ""
    assert ends_early(question, sql, "2028-01-31") == ""
    # Thirteen month ends are one too many, but no other period.
    assert ends_early(question, f"SELECT 1 FROM {FACT} WHERE month_end >= '2025-08-31'") == ""


def test_two_quarters_of_which_the_data_has_one():
    text = ends_early("in the last two quarters", f"SELECT 1 FROM {FACT} f WHERE f.month_end > '2026-06-27'")
    assert "not the last 2 quarters" in text and "INTERVAL 2 QUARTER." in text and "f.month_end > (SELECT" in text


MAKERS, MAKER_NAMES = "lakehouse.gld_vulnerabilities.fct_maker_year", "lakehouse.gld_vulnerabilities.dim_maker"


def counted(sql, names=(), rows=()):
    tables = {
        "fct_maker_year": [
            {"name": "maker", "type": "string"},
            {"name": "year", "type": "int"},
            {"name": "flaws", "type": "long"},
            {"name": "exploited", "type": "long"},
            {"name": "highest_score", "type": "double"},
        ],
        "dim_maker": [{"name": "maker", "type": "string"}, {"name": "name", "type": "string"}],
    }
    result = {"columns": [{"name": n} for n in names], "rows": [list(r) for r in rows]}
    return asked.counted(sql, result, lambda ns, table: tables[table])


def test_a_figure_that_is_counted_and_not_added_up():  # ADR-0208
    """What bonsai-2:9b did on the full tables: each maker has one row for the year, so each had one attack."""
    sql = (
        f"SELECT m.name AS maker, COUNT(f.exploited) AS attack_count FROM {MAKERS} f JOIN {MAKER_NAMES} m "
        "ON f.maker = m.maker WHERE f.year = 2026 GROUP BY m.name ORDER BY attack_count DESC LIMIT 10"
    )
    text = counted(sql, ["maker", "attack_count"], [["Cacti", 1], ["QNAP", 1], ["Grafana", 1]])
    assert "COUNT(exploited) counts the rows" in text
    assert text.endswith(
        sql.replace("COUNT(", "SUM(").replace("dim_maker m", "dim_maker AS m").replace("year f", "year AS f")
    )
    # Its name does not say that it is a number of something, and the result does not either.
    assert counted(sql, ["maker", "attack_count"], [["Cacti", 3], ["QNAP", 1]]) == ""


def test_a_column_that_is_called_flaws_has_a_number_in_it():
    sql = f"SELECT maker FROM {MAKERS} GROUP BY maker ORDER BY COUNT(flaws) DESC LIMIT 3"
    assert counted(sql, ["maker"], [["a"], ["b"]]).endswith("ORDER BY SUM(flaws) DESC LIMIT 3")


@pytest.mark.parametrize(
    "select",
    [
        "maker, count(*) AS n",
        "maker, count(year) AS n",
        "maker, count(DISTINCT flaws) AS n",
        "maker, count(highest_score) AS n",
        "maker, sum(flaws) AS n",
    ],
)
def test_what_may_be_counted(select):
    assert counted(f"SELECT {select} FROM {MAKERS} GROUP BY maker", ["maker", "n"], [["a", 1], ["b", 1]]) == ""


def test_a_count_without_groups_or_a_text_that_is_no_query():
    assert counted(f"SELECT count(flaws) AS n FROM {MAKERS}", ["n"], [[1]]) == counted("SELEC") == ""


HOMES = [
    {"name": "county_name", "type": "string", "doc": ""},
    {"name": "homes", "type": "bigint", "doc": "New homes that were allowed"},
    {"name": "homes_change_pct", "type": "double", "doc": "Against the year before"},
    {"name": "value_usd_growth", "type": "double", "doc": "Against the year before"},
]


def ranked(question: str, order: str) -> str:
    sql = f"SELECT county_name, homes, homes_change_pct AS c FROM lakehouse.gld_h.fct_county ORDER BY {order} LIMIT 5"
    return asked.missed(question, sql, lambda ns, table: HOMES)


@pytest.mark.parametrize(
    "order",
    ["homes_change_pct DESC", "c DESC", "3 DESC", "homes_change_pct DESC NULLS LAST", "abs(homes_change_pct) DESC"],
)
def test_the_most_is_not_the_highest_change(order):  # ADR-0216
    """What a small model wrote: its first county went from 1 home to 9."""
    for question in (
        "Which counties allowed the most new homes?",
        "Which counties built the most new homes this year, and how did that change?",
    ):
        text = ranked(question, order)
        assert "homes_change_pct" in text and "Order by homes: SELECT county_name" in text
        assert "ORDER BY homes DESC" in text and text.endswith("LIMIT 5")
    assert ranked("Which are the top counties for homes?", "value_usd_growth DESC").endswith("the figure itself")


@pytest.mark.parametrize(
    "question, order",
    [
        ("Which counties allowed the most new homes?", "homes DESC"),
        ("Which counties allowed the most new homes?", "homes_change_pct"),
        ("Where did new homes grow the most?", "homes_change_pct DESC"),
        ("Which counties had the biggest increase in homes?", "homes_change_pct DESC"),
        ("Which counties allowed the most homes compared with the year before, in percent?", "homes_change_pct DESC"),
        ("List the counties by change", "homes_change_pct DESC"),
    ],
)
def test_a_ranking_by_change_that_was_asked_for(question, order):
    assert ranked(question, order) == ""


PEOPLE = [
    {"name": "country", "type": "string", "doc": ""},
    {"name": "year", "type": "int", "doc": "Year"},
    {"name": "as_of_date", "type": "date", "doc": "Day on which people were counted"},
    {"name": "hosted", "type": "bigint", "doc": "The same people each year, so take one year and never add years"},
    {"name": "applications", "type": "bigint", "doc": "New requests in the year"},
]


def people(select: str) -> str:
    return asked.missed("Who hosts them?", f"SELECT country, {select}", lambda ns, table: PEOPLE)


def test_people_who_are_counted_each_year_are_not_added_up_over_years():  # ADR-0217
    table = "FROM lakehouse.gld_r.fct_country_year"
    text = people(f"sum(hosted) {table} WHERE year >= 2020 GROUP BY 1")
    assert text.startswith("hosted must not be added up") and f"year = (SELECT max(year) {table})" in text
    for fine in (
        f"sum(hosted) {table} WHERE year = 2025 GROUP BY 1",
        f"sum(hosted) {table} WHERE year = (SELECT max(year) {table}) GROUP BY 1",
        f"year, sum(hosted) {table} GROUP BY 1, 2",
        f"sum(applications) {table} WHERE year >= 2020 GROUP BY 1",
    ):
        assert people(fine) == ""


HOMES_OF_YEARS = [
    {"name": "county", "type": "string", "doc": "County"},
    {"name": "year", "type": "int", "doc": "Year"},
    {"name": "homes", "type": "long", "doc": "New homes"},
    {
        "name": "homes_change_pct",
        "type": "double",
        "doc": "homes against the year before, %. Large where few were built",
    },
    {"name": "homes_change_5y_pct", "type": "double", "doc": "homes against five years before, %"},
]
HOW_CHANGED = "Which counties built the most new homes this year, and how did that change?"


def older(sql: str, question: str = HOW_CHANGED) -> str:
    return asked.older_change(question, sql, lambda ns, t: HOMES_OF_YEARS, lambda q: [[2025]])


def test_the_change_of_an_older_year_is_not_the_newest_one():  # ADR-0220
    """What bonsai-2:9b did on the real figures: it gave the changes from 2023 to 2024 as those from 2024 to 2025."""
    ask = "SELECT county, homes_change_pct, year FROM lakehouse.gld_homes.fct_county_year WHERE {} ORDER BY homes DESC"
    text = older(ask.format("year = 2024"))
    assert "homes_change_pct in the rows of 2024 is the change from 2023 to 2024" in text
    assert "from 2024 to 2025 is in the rows with year = 2025" in text
    assert "2023 to 2024" in older(ask.format("fct_county_year.year = 2024 AND homes > 5"))
    for where in ("year = 2025", "year IN (2024, 2025)", "year >= 2024", "year = 2024 OR year = 2025", "homes = 2024"):
        assert older(ask.format(where)) == "", where
    assert older(ask.format("year = 2024"), "How did building change in 2024?") == ""  # the question names it
    assert older("SELECT county, homes FROM lakehouse.gld_homes.fct_county_year WHERE year = 2024") == ""
    assert older(ask.replace("change_pct", "change_5y_pct").format("year = 2024")) == ""
    assert older("SELECT nothing FROM") == older("SELECT 1") == ""


def test_a_total_of_twelve_months_beside_the_payments_of_each_day_is_left_out():
    """What bonsai-2:9b did on the real figures: 21 billion dollars paid back, and nine trillion beside it."""
    columns = [
        {"name": "day", "type": "date", "doc": "Working day"},
        {"name": "fiscal_year", "type": "int", "doc": "Ends in September"},
        {"name": "paid_usd", "type": "double", "doc": "Paid on that day"},
        {"name": "paid_12m_usd", "type": "double", "doc": "Paid in the twelve months until that day"},
    ]

    def why(select: str, order: str = "fiscal_year DESC") -> str:
        sql = f"SELECT {select} FROM lakehouse.gld_g.fct_day GROUP BY fiscal_year ORDER BY {order}"
        return asked.missed("How much was paid back?", sql, lambda ns, table: columns)

    both = why("fiscal_year, sum(paid_usd) AS paid, sum(paid_12m_usd) AS year")
    assert both.startswith("paid_12m_usd is a total of a longer time")
    assert asked.better(both) == (
        "SELECT fiscal_year, SUM(paid_usd) AS paid FROM lakehouse.gld_g.fct_day GROUP BY fiscal_year "
        "ORDER BY fiscal_year DESC"
    )
    assert "day = (SELECT max(day)" in why("fiscal_year, sum(paid_12m_usd) AS year")
    assert "day = (SELECT max(day)" in why("sum(paid_usd) AS paid, sum(paid_12m_usd) AS year", "year")
    assert why("fiscal_year, sum(paid_usd) AS paid, max(paid_12m_usd) AS year") == ""
    assert "SUM(paid_usd) AS paid FROM" in asked.better(
        why("fiscal_year, sum(paid_usd) AS paid, sum(PAID_12M_USD) AS y")
    )


def test_the_corrected_query_can_be_read_from_what_was_said():  # ADR-0221
    why = missed("How much is on deposit?", f"SELECT country_code, sum(deposits_usd) FROM {FACT} GROUP BY 1")
    fixed = asked.better(why)
    assert fixed.startswith("SELECT country_code") and "WHERE month_end = (SELECT MAX(month_end)" in fixed
    assert missed("How much is on deposit?", fixed) == ""
    assert asked.reason(why) == (
        "deposits_usd must not be added up over time, and this query adds the rows of every month_end"
    )
    joined = missed("How much is on deposit?", f"SELECT c.country_name, sum(f.deposits_usd) {JOIN} GROUP BY 1")
    assert joined and asked.better(joined) == ""  # with two tables it is not clear where the condition belongs


BY_NAME = {
    "fct_county_year": [
        {"name": "county", "type": "string", "doc": "County"},
        {"name": "state", "type": "string", "doc": "State"},
        {"name": "year", "type": "int", "doc": "Year"},
        {"name": "population", "type": "long", "doc": "People on 1 July"},  # does not say that years must stay apart
        {"name": "deaths", "type": "long", "doc": "Deaths of the year"},
        {"name": "population_change_pct", "type": "double", "doc": "Against the year before, %"},
    ],
    "dim_county": [
        {"name": "county", "type": "string", "doc": ""},
        {"name": "population", "type": "long", "doc": "In the newest year"},
    ],
}


@pytest.mark.parametrize(
    "sql, wrong",
    [
        ("SELECT state, sum(population) AS people FROM {t} GROUP BY 1 ORDER BY 2 DESC", True),
        ("SELECT state, sum(population) AS people FROM {t} WHERE year = 2025 GROUP BY 1", False),
        ("SELECT year, sum(population) FROM {t} GROUP BY 1", False),
        ("SELECT state, 1e5 * sum(deaths) / sum(population) FROM {t} GROUP BY 1", False),  # of all years together
        ("SELECT state, sum(deaths) FROM {t} GROUP BY 1", False),
        ("SELECT sum(population) FROM lakehouse.gld_x.dim_county", False),  # each county once
    ],
)
def test_people_are_not_added_up_over_years_even_where_nothing_says_so(sql, wrong):  # ADR-0221
    text = asked.missed("How many?", sql.format(t="lakehouse.gld_x.fct_county_year"), lambda ns, table: BY_NAME[table])
    assert text.startswith("population must not be added up over time") is wrong
    assert ("WHERE year = (SELECT MAX(year)" in asked.better(text)) is wrong


HOSTS = [
    {"name": "country", "type": "string", "doc": "Country"},
    {"name": "year", "type": "int", "doc": "Year"},
    {"name": "is_complete", "type": "boolean", "doc": "False: half a year"},
    {"name": "hosted", "type": "long", "doc": "People who found refuge in it. Never add years"},
    {"name": "refugees_hosted", "type": "long", "doc": "Of hosted, refugees. Never add years"},
    {"name": "returned", "type": "long", "doc": "Refugees who went home in the year"},
]
IN_YEAR = "lakehouse.gld_refugees.fct_country_year"


@pytest.mark.parametrize("by", ["hosted", "1", "country_hosting"])
def test_a_number_is_not_the_name_of_a_country(by):  # ADR-0221
    """What bonsai-2:9b did next: ``hosted`` is how many people a country hosts, not which country it is."""
    ask = "SELECT hosted AS country_hosting, sum(refugees_hosted) AS n FROM {} GROUP BY {} ORDER BY n DESC LIMIT 3"
    text = asked.missed("Which countries host the most refugees?", ask.format(IN_YEAR, by), lambda ns, t: HOSTS)
    assert text.startswith("hosted is a number, not the name of a country") and "must not be added up" in text
    con = duckdb.connect()
    con.execute("CREATE TABLE t (country TEXT, year INT, is_complete BOOLEAN, hosted BIGINT, refugees_hosted BIGINT)")
    con.execute("INSERT INTO t VALUES ('A', 2025, true, 9, 8), ('A', 2026, false, 3, 2), ('B', 2026, false, 5, 4)")
    assert con.execute(asked.better(text).replace(IN_YEAR, "t")).fetchall() == [("B", 4), ("A", 2)]


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT country, sum(returned) AS n FROM {} GROUP BY 1",
        "SELECT country, returned AS country_returned FROM {} WHERE year = 2026",  # not grouped by it
        "SELECT returned AS size, count(*) FROM {} GROUP BY 1",  # how many have each number
        "SELECT year AS country_year, sum(returned) FROM {} GROUP BY 1",
    ],
)
def test_a_number_can_be_grouped_by(sql):
    assert asked.missed("How many?", sql.format(IN_YEAR), lambda ns, t: HOSTS) == ""


def test_people_who_are_there_in_june_are_not_too_few(  # ADR-0221
):
    def told(what: str) -> str:
        sql = f"SELECT country, {what} FROM {IN_YEAR} WHERE year = (SELECT max(year) FROM {IN_YEAR})"
        return asked.unfinished(sql, {"rows": [["A", 1]]}, lambda ns, t: HOSTS, lambda q: [[2026]])

    assert told("refugees_hosted") == ""
    assert f"take year = (SELECT max(year) FROM {IN_YEAR} WHERE is_complete)" in told("returned")
    assert told("returned, refugees_hosted")


CITIES = "lakehouse.gld_households.fct_city_year"
CITY_COLUMNS = [
    {"name": "city", "type": "string"},
    {"name": "year", "type": "int"},
    {"name": "is_whole", "type": "boolean"},
    {"name": "population", "type": "long"},
    {"name": "commute_minutes", "type": "double"},
    {"name": "work_from_home_pct", "type": "double"},
]
COMMUTES = "Which big cities have the longest commute, and where do most people work from home?"
LONGEST = f"SELECT city, commute_minutes, work_from_home_pct FROM {CITIES} WHERE year = 2023"
LONGEST += " ORDER BY commute_minutes DESC LIMIT 10"


def old_year(question: str, sql: str, years: dict[int, int] | None = None) -> str:
    """``years``: how many rows with a commute each year has."""
    con = duckdb.connect()
    con.execute("CREATE TABLE cities (city VARCHAR, year INT, is_whole BOOL, commute_minutes DOUBLE)")
    for year, n in (years or {2023: 4, 2024: 4, 2025: 4, 2026: 4}).items():
        con.execute(f"INSERT INTO cities SELECT 'x', {year}, true, 30 FROM range({n})")
        con.execute(f"INSERT INTO cities SELECT 'x', {year}, true, NULL FROM range(4)")

    def run(query: str) -> list[list]:
        return [list(r) for r in con.sql(query.replace(CITIES, "cities")).fetchall()]

    return asked.old_year(question, sql, lambda ns, table: CITY_COLUMNS, run, 2026)


def test_the_newest_whole_year_counts_when_none_is_named():  # ADR-0236
    """bonsai-2:9b took 2023 from a table that goes to 2025, and saw all its years before it answered."""
    text = old_year(COMMUTES, LONGEST)
    assert f"{CITIES} has 2025, which is newer than 2023" in text
    assert text.endswith(LONGEST.replace("2023", "2025"))
    assert "has 2024" in old_year(COMMUTES, LONGEST, {2023: 4, 2024: 3, 2025: 1})  # 2025 has hardly begun
    assert old_year(COMMUTES, LONGEST, {2023: 4, 2026: 4}) == ""  # the year is not over
    assert old_year(COMMUTES, LONGEST.replace("2023", "2025")) == ""


@pytest.mark.parametrize(
    ("question", "sql"),
    [
        ("Which cities had the longest commute in 2023?", LONGEST),
        ("Which cities had the longest commute two years ago?", LONGEST),
        ("Where did the commute grow most?", LONGEST),
        (COMMUTES, LONGEST.replace("year = 2023", "year IN (2023, 2024)")),
        (COMMUTES, LONGEST.replace("year = 2023", "year = 2023 OR year = 2024")),
        (COMMUTES, LONGEST.replace("WHERE year = 2023", "")),
        (COMMUTES, "SELECT FROM WHERE ("),
    ],
)
def test_a_year_that_was_meant_stays(question, sql):  # ADR-0236
    assert old_year(question, sql) == ""


def second_list(question: str, sql: str):
    return asked.second_list(question, sql, lambda ns, table: CITY_COLUMNS)


def test_two_rankings_need_two_queries():  # ADR-0236
    column, sql = second_list(COMMUTES, LONGEST)
    assert column == "work_from_home_pct"
    assert sql == LONGEST.replace("ORDER BY commute_minutes", "ORDER BY work_from_home_pct")
    assert asked.ranked_by(sql, column) and not asked.ranked_by(LONGEST, column) and not asked.ranked_by("(", column)
    assert second_list(COMMUTES, sql)[0] == "commute_minutes"


@pytest.mark.parametrize(
    ("question", "sql"),
    [
        ("Which cities have the longest commute, and how many people work from home there?", LONGEST),
        ("Which cities have the longest commute?", LONGEST),
        (COMMUTES, LONGEST.replace(" LIMIT 10", "")),  # all cities are there
        (COMMUTES, LONGEST.replace(", work_from_home_pct", "")),
        ("Which cities have the longest commute, and which are the largest?", LONGEST),  # nothing beside fits
        (COMMUTES, "SELECT FROM WHERE ("),
    ],
)
def test_one_ranking_needs_no_second_query(question, sql):  # ADR-0236
    assert second_list(question, sql) is None


DEGREES = "Which three bachelor's degrees pay the most four years after graduation?"
USA = "lakehouse.gld_colleges.fct_usa_program"
BY_DEGREE = f"SELECT degree, AVG(earnings) AS paid FROM {USA} GROUP BY degree ORDER BY paid DESC LIMIT 3"


def too_few(question: str, sql: str, rows: list[list], *more: str) -> str:
    texts = [{"name": c, "type": "string"} for c in ("degree", "program_code", *more)]
    columns = [*texts, {"name": "earnings", "type": "long"}]
    return asked.too_few(question, sql, {"rows": rows}, lambda ns, table: columns)


def test_two_groups_are_not_the_three_that_were_asked_for():  # ADR-0237
    """bonsai-2:9b answered with master and bachelor, and said that the data has no other bachelor's degrees."""
    rows = [["master", 145571], ["bachelor", 96301]]
    text = too_few(DEGREES, BY_DEGREE, rows)
    assert "there are only 2 values of degree, of which it names one" in text
    assert text.endswith(
        f"SELECT program_code, AVG(earnings) AS paid FROM {USA} WHERE degree = 'bachelor' "
        "GROUP BY program_code ORDER BY paid DESC LIMIT 3"
    )
    text = too_few(DEGREES, BY_DEGREE, rows, "program")  # the model chooses
    assert text.endswith("another column (program_code, program)")
    for question in (
        "Which degrees pay the most?",
        "Which two bachelor's degrees pay the most?",
        "Which three pay most?",
    ):
        assert too_few(question, BY_DEGREE, rows) == ""
    assert too_few("Which three pay most, a bachelor or a master?", BY_DEGREE, rows) == ""
    assert too_few(DEGREES, "SELECT FROM WHERE (", rows) == "" == too_few(DEGREES, BY_DEGREE, [])


LOSERS = "Which countries will lose the most people until 2050, in percent?"
AREAS = "lakehouse.gld_population.fct_area"


def beyond(question: str, sql: str) -> str:
    con = duckdb.connect()
    con.execute(
        "CREATE TABLE a AS SELECT * FROM (VALUES ('Moldova', 2026, -20.1, DATE '2026-06-30', 1950), "
        "('Niger', 2026, 95.0, DATE '2026-09-30', 2020)) t(area, year_now, change_to_2050_pct, quarter_end, since)"
    )
    return asked.beyond(question, sql, lambda q: [list(r) for r in con.execute(q.replace(AREAS, "a")).fetchall()])


def test_a_year_that_no_row_has_is_told_with_the_query_to_use():  # ADR-0245
    """What bonsai-2:9b asked five times, until it said that the tables do not fit together."""
    sql = f"SELECT f.area FROM {AREAS} AS f WHERE f.year_now = 2024 ORDER BY f.change_to_2050_pct DESC LIMIT 20"
    text = beyond(LOSERS, sql)
    assert text.startswith("f.year_now is 2026 in every row, and no row has year_now = 2024; ")
    assert asked.better(text) == sql.replace("2024", "2026")


def test_a_day_that_is_no_end_of_a_quarter_becomes_the_one_before():  # ADR-0245
    sql = f"SELECT area FROM {AREAS} WHERE quarter_end = CAST('2026-08-31' AS DATE)"
    text = beyond("How many people live in Niger?", sql)
    assert "quarter_end goes from 2026-06-30 to 2026-09-30, and no row has" in text
    assert asked.better(text) == f"SELECT area FROM {AREAS} WHERE quarter_end = '2026-06-30'"


def test_a_number_that_the_user_named_is_not_changed():  # ADR-0245
    text = beyond("How many people lived in Niger in 2024?", f"SELECT area FROM {AREAS} WHERE year_now = 2024")
    assert "year_now is 2026 in every row" in text and not asked.better(text)
    text = beyond("Where will they double?", f"SELECT area FROM {AREAS} WHERE change_to_2050_pct > 100")
    assert text == "change_to_2050_pct goes from -20.1 to 95.0, and no row has change_to_2050_pct > 100"


@pytest.mark.parametrize(
    "where",
    [
        "year_now = 2026",
        "since = 1950 AND area = 'Niger'",  # each is there, together they are not
        "NOT year_now = 2024",
        "area = '2024'",  # a text
        "area = 'Chad'",
        "nothing = 3",
    ],
)
def test_conditions_that_rows_can_meet_are_left_alone(where):  # ADR-0245
    def run(q: str) -> list[list]:
        return [] if "nothing" in q else [[1, 1, 2, 1]]

    sql = f"SELECT area FROM {AREAS} WHERE {where}"
    assert (asked.beyond(LOSERS, sql, run) if "nothing" in where else beyond(LOSERS, sql)) == ""
    assert beyond(LOSERS, "SELECT FROM WHERE (") == ""


BY_CHANGE = f"SELECT area, ROUND(change_to_2050_pct, 1) AS change FROM {AREAS} ORDER BY change_to_2050_pct DESC LIMIT 5"


def test_the_most_lost_are_not_the_most_gained():  # ADR-0245
    text = asked.wrong_end(LOSERS, BY_CHANGE, {"rows": [["Niger", 95.0], ["Chad", 80.0]]})
    assert "lose the most, and all of these gain" in text
    assert duckdb.connect().execute(
        "WITH a AS (SELECT * FROM (VALUES ('Niger', 95), ('Moldova', -20), ('Oz', NULL)) t(area, change_to_2050_pct)) "
        + asked.better(text).replace(AREAS, "a")
    ).fetchall()[0] == ("Moldova", -20)
    up = BY_CHANGE.replace("DESC", "ASC")
    text = asked.wrong_end("Which countries grow fastest?", up, {"rows": [["Moldova", -20.1]]})
    assert "gain the most, and all of these lose" in text and "DESC" in asked.better(text)


@pytest.mark.parametrize(
    ("question", "sql", "rows"),
    [
        (LOSERS, BY_CHANGE.replace("DESC", "ASC"), [["Moldova", -20.1]]),
        (LOSERS, BY_CHANGE, [["Niger", 95.0], ["Moldova", -20.1]]),  # they are among the rows
        (LOSERS, BY_CHANGE.replace(" LIMIT 5", ""), [["Niger", 95.0]]),
        ("Which countries grow the most?", BY_CHANGE, [["Niger", 95.0]]),
        ("Which countries gain and which lose the most?", BY_CHANGE, [["Niger", 95.0]]),
        ("Which countries lose the least?", BY_CHANGE, [["Niger", 95.0]]),
        (LOSERS, "SELECT area, people FROM x ORDER BY people DESC LIMIT 5", [["Niger", 95.0]]),
        (LOSERS, "SELECT area FROM x ORDER BY change DESC LIMIT 5", [["Niger"]]),
        (LOSERS, BY_CHANGE, []),
        (LOSERS, "SELECT FROM WHERE (", [["Niger", 95.0]]),
    ],
)
def test_an_order_that_fits_stays(question, sql, rows):  # ADR-0245
    assert asked.wrong_end(question, sql, {"rows": rows}) == ""


VISITORS = "SELECT year, people, change_pct FROM lakehouse.gld_borders.fct_border_year ORDER BY year DESC"
BY_YEAR = {
    "columns": [{"name": "year"}, {"name": "people"}, {"name": "change_pct"}],
    "rows": [[2026, 30, -2.0], [2025, 36, -21.0], [2024, 46, 9.0], [2023, 42, 52.0], [2022, 27, 324.0]],
}
FEWER = "Do fewer Canadians drive into the USA than before?"


def test_an_answer_that_stops_before_the_newest_year_hears_the_rest():  # ADR-0252
    text = asked.stops_early(FEWER, "In 2023 there were 42, and 27 in 2022.", VISITORS, BY_YEAR, 2026)
    assert "ends in 2023, but the result goes on until 2026" in text
    assert "year = 2025, people = 36, change_pct = -21.0" in text
    text = asked.stops_early("Do people move less now?", "42 in 2023 and 27 in 2022", VISITORS, BY_YEAR, 2030)
    assert "ends in 2023" in text


@pytest.mark.parametrize(
    ("question", "answer", "sql"),
    [
        (FEWER, "Yes: 36 in 2025 after 46 in 2024.", VISITORS),  # 2026 is not over
        (FEWER, "Yes, 21% fewer.", VISITORS),
        (FEWER, "36 in 2025, 42 in 2023", VISITORS),
        ("Did fewer drive in 2023 than before?", "42 in 2023, 27 in 2022", VISITORS),
        ("In which years did most people come?", "42 in 2023, 27 in 2022", VISITORS),
        (FEWER, "Most came in 2023 and 2022.", VISITORS.replace("ORDER BY year", "ORDER BY people")),
        (FEWER, "2,023 people and 2,022 cars", VISITORS),
        (FEWER, "42 in 2023, 27 in 2022", "SELECT FROM WHERE ("),
        (FEWER, "42 in 2023, 27 in 2022", "SELECT people FROM x"),
    ],
)
def test_an_answer_up_to_now_stays(question, answer, sql):  # ADR-0252
    result = BY_YEAR if "year" in sql or "FROM WHERE" in sql else {"columns": [{"name": "people"}], "rows": [[1]]}
    assert asked.stops_early(question, answer, sql, result, 2026) == ""


def test_years_without_figures_are_no_newer_years():  # ADR-0252
    empty = BY_YEAR | {"rows": [[2025, None, None], *BY_YEAR["rows"][3:]]}
    assert asked.stops_early(FEWER, "42 in 2023, 27 in 2022", VISITORS, empty, 2026) == ""
    assert asked.stops_early(FEWER, "42 in 2023, 27 in 2022", VISITORS, {"columns": [], "rows": []}, 2026) == ""
