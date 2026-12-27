"""What a model should learn from (ADR-0174), on real loans of the evaluation lake."""

import json

import pytest
from openlakehouse import agent, evals, train_plan
from openlakehouse.security import Principal
from openlakehouse_ml.pipelines import train_tabular

ENGINEER = Principal("1", "u", "engineer")
LOANS = "gld_loans.fct_loan"


@pytest.fixture
def lake():
    lake = evals.Lake(loans=True)
    lake.TABLES = dict(lake.TABLES)
    with evals.fake_tools(lake):
        yield lake


def plan(**args):
    return train_plan.plan(ENGINEER, {"table": LOANS, "target": "is_charged_off", **args})


def test_the_column_that_tells_the_answer_is_left_out(lake):
    out = plan()
    assert out["pipeline"] == "train_tabular"
    p = train_tabular.resolve_params(out["params"])  # the pipeline accepts it
    assert p["features"] == "state_code,amount_usd,jobs" and p["time_column"] == "approved_on"
    assert "charged_off_usd (tells 86% of it)" in out["reason"] and "15.4% of the rows" in out["reason"]
    assert p["model_name"] == "fct_loan_is_charged_off"


def add(lake, table, columns, sql):
    ns, name = table.split(".")
    lake.TABLES[(ns, name)] = columns
    lake.COMMENTS = {**lake.COMMENTS, name: "x"}
    lake.con.execute(f"CREATE TABLE {table} AS {sql}")


def test_ids_years_and_columns_that_never_change_are_left_out(lake):
    columns = [
        ("loan_id", "string"),
        ("fiscal_year", "long"),
        ("program", "string"),
        *lake.TABLES[("gld_loans", "fct_loan")],
    ]
    add(
        lake,
        "gld_loans.fct_wide",
        columns,
        "SELECT 'L' || row_number() OVER () AS loan_id, year(approved_on) AS fiscal_year, '7a' AS program, * "
        "FROM gld_loans.fct_loan",
    )
    p = plan(table="gld_loans.fct_wide", leave_out=["jobs"])["params"]
    assert p["entity_column"] == "loan_id" and set(p["features"].split(",")) == {"state_code", "amount_usd"}


def test_a_filter_is_written_the_way_the_pipeline_reads_it(lake):
    where = "approved_on < DATE '2009-01-01' AND jobs IS NOT NULL"
    p = train_tabular.resolve_params(plan(where=where)["params"])
    assert p["where"] == "approved_on < '2009-01-01' AND NOT jobs IS NULL"
    assert train_plan.row_filter("is_paid and not is_late") == "is_paid = TRUE AND NOT is_late = TRUE"
    assert train_plan.row_filter("  ") == ""


@pytest.mark.parametrize(
    ("change", "why"),
    [
        ({"table": "fct_loan"}, "table must be"),
        ({"table": "gld_loans.gone"}, "not found"),
        ({"target": "outcome"}, "has no column 'outcome'. Its columns are approved_on"),
        ({"target": "approved_on"}, "predicts a number, a yes/no column or a text"),
        ({"where": "year(approved_on) > 2003"}, "where can only compare"),
        ({"where": "jobs > 1; drop table x"}, "one condition"),
        ({"where": "jobs > (select max(jobs) from x)"}, "where can only compare"),
        ({"where": "approved_on < '2000-06-01'"}, "too few to learn"),
        ({"where": "is_charged_off"}, "too few"),
        ({"where": "is_charged_off = is_charged_off or"}, "not a condition"),
        ({"table": "gld_sales.fct_orders", "target": "amount"}, "has no date"),
    ],
)
def test_what_cannot_work_is_said(lake, change, why):
    with pytest.raises(ValueError, match=why.replace("(", r"\(").replace("?", r"\?")):
        plan(**change)


def test_a_text_is_a_choice_between_its_labels(lake):
    sql = (
        "SELECT *, CASE WHEN amount_usd > 500000 THEN 'large' WHEN is_charged_off THEN 'failed' ELSE 'paid' END AS "
        "outcome, 'x' || hash(rowid) % 400 AS many FROM gld_loans.fct_loan"
    )
    columns = [*lake.TABLES[("gld_loans", "fct_loan")], ("outcome", "string"), ("many", "string")]
    add(lake, "gld_loans.fct_kind", columns, sql)
    out = plan(table="gld_loans.fct_kind", target="outcome")
    assert "which outcome a row has, one of 3" in out["reason"] and "is_charged_off" not in out["params"]["features"]
    train_tabular.resolve_params(out["params"])
    with pytest.raises(ValueError, match="many has [0-9]+ different values.*puts them into groups"):
        plan(table="gld_loans.fct_kind", target="many")


def test_for_two_labels_a_column_tells_as_much_as_for_yes_and_no(lake):
    add(lake, "gld_loans.fct_two", [], "SELECT *, is_charged_off::VARCHAR AS said FROM gld_loans.fct_loan")
    types = {"state_code": "string", "amount_usd": "double", "charged_off_usd": "double"}
    asks = (
        train_plan.look_sql("gld_loans.fct_two", "is_charged_off", types, ""),
        train_plan.look_sql_labels("gld_loans.fct_two", "said", types, ""),
    )
    yes_no, labels = (
        {r[0]: r[3] for r in lake.con.execute(q.replace("lakehouse.", "")).fetchall() if r[0]} for q in asks
    )
    assert labels == pytest.approx(yes_no) and labels["charged_off_usd"] > 0.8


def test_the_foundation_model_when_asked(lake):
    asked = plan(model_family="tabicl")
    assert asked["params"]["model_family"] == "tabicl" and "not trained" in asked["reason"]
    usual = plan()
    assert usual["params"]["model_family"] == "best" and "Tries every kind of model" in usual["reason"]
    with pytest.raises(ValueError, match="model_family must be one of"):
        plan(model_family="gpt")


def test_only_one_answer_is_said(lake):
    add(
        lake,
        "gld_loans.fct_paid",
        lake.TABLES[("gld_loans", "fct_loan")],
        "SELECT * REPLACE (false AS is_charged_off) FROM gld_loans.fct_loan",
    )
    with pytest.raises(ValueError, match="always no"):
        plan(table="gld_loans.fct_paid")


def test_the_tool_is_offered_when_someone_speaks_of_it(control_db):
    def offered(text, role="engineer"):
        return "propose_training" in {t["function"]["name"] for t in agent.tool_specs(Principal("1", "u", role), text)}

    asks = [
        "Train a model on the loans",
        "Which customers will leave next month?",
        "predict which flights are late",
        "the probability that a loan fails",
        "use machine learning",
    ]
    assert [offered(a) for a in asks] == [True] * len(asks)
    assert not offered("How many loans failed in 2009?") and not offered(asks[0], "analyst")
    assert "propose_training" not in agent._system(ENGINEER, agent.tool_specs(ENGINEER))


def test_the_model_is_told_what_was_left_out(lake):
    turn = agent.Turn()
    said = agent._propose(ENGINEER, "propose_training", {"table": LOANS, "target": "is_charged_off"}, turn)
    assert said.startswith("Proposed.") and "charged_off_usd" in said and len(turn.proposals) == 1
    assert "lender" not in json.dumps(turn.proposals)
    wrong = agent._propose(ENGINEER, "propose_training", {"table": LOANS, "target": "failed"}, turn)
    assert wrong.startswith("Error: target: ") and len(turn.proposals) == 1
