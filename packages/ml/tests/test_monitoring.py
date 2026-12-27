"""Checks of a trained model on rows that came later (ADR-0179)."""

import datetime as dt
import json

import numpy as np
import pandas as pd
import pyarrow as pa
import pytest
from openlakehouse_ml.monitoring import after, check, check_model, lead, moved_by, verdict
from openlakehouse_ml.pipelines import train
from test_tabular import params

SCHEMA = pa.schema(
    [
        ("loan_id", pa.string()),
        ("approved_on", pa.date32()),
        ("lender", pa.string()),
        ("amount_usd", pa.float64()),
        ("is_failed", pa.bool_()),
    ]
)
RISK = {"careful": 0.03, "usual": 0.2, "reckless": 0.6}


def rows(first_day, days, risk=RISK, scale=1.0, answered=True, seed=1):
    rng = np.random.default_rng(seed)
    n = days * 20
    lender = rng.choice(list(risk), n)
    failed = rng.random(n) < np.array([risk[x] for x in lender])
    start = dt.date(2010, 1, 1) + dt.timedelta(days=first_day)
    return pa.table(
        {
            "loan_id": [f"L{first_day + i // 20:05d}-{i % 20}" for i in range(n)],
            "approved_on": [start + dt.timedelta(days=i // 20) for i in range(n)],
            "lender": lender.tolist(),
            "amount_usd": rng.lognormal(11, 1, n) * scale,
            "is_failed": [bool(x) if answered else None for x in failed],
        },
        schema=SCHEMA,
    )


@pytest.fixture
def model(make_ctx, catalog, mlflow_uri):
    """A model of loans over 100 days, tested on the last 20 of them, as champion."""
    from mlflow import MlflowClient

    catalog.create_namespace("gld_test")
    table = catalog.create_table("gld_test.paid", schema=SCHEMA)
    table.append(rows(0, 100))
    train(make_ctx(asked()))
    client = MlflowClient(mlflow_uri)
    client.set_registered_model_alias("will_it_fail", "champion", "1")
    return client


def asked(**kw):
    return params("gld_test.paid", features="lender,amount_usd", **kw)


def add(catalog, table):
    catalog.load_table("gld_test.paid").append(table)


def look(make_ctx, **kw):
    ctx = make_ctx(check_model.resolve_params({"model_name": "will_it_fail", **kw}), "check_model")
    return json.loads(check(ctx).message), ctx


def test_new_rows_like_the_old_ones(make_ctx, catalog, model):
    out, _ = look(make_ctx)
    assert out["status"] == "no new rows" and out["new_rows"] == 0
    add(catalog, rows(100, 40, seed=2))
    out, ctx = look(make_ctx)
    assert out["status"] == "fine" and out["new_rows"] == out["rows_with_answer"] == 800
    assert out["lead_now"] == pytest.approx(out["lead_when_tested"], abs=0.08) and out["columns_moved"] == []
    assert all(c["passed"] for c in ctx.checks)
    kept = catalog.load_table("gld_ml.model_checks").scan().to_arrow().to_pylist()
    assert sorted(r["status"] for r in kept) == ["fine", "no new rows"] and kept[0]["newer_than"] == "2010-04-10"
    columns = catalog.load_table("gld_ml.model_check_columns").scan().to_arrow().to_pylist()
    assert {r["column_name"] for r in columns} == {"lender", "amount_usd"} and all(r["moved_by"] < 0.1 for r in columns)
    told = json.loads(model.get_model_version("will_it_fail", "1").tags["olh.check"])
    assert told["status"] == "fine" and told["advice"] == out["advice"]


def test_a_world_that_turned_round_makes_the_model_worse(make_ctx, catalog, model):
    add(catalog, rows(100, 40, risk={"careful": 0.6, "usual": 0.2, "reckless": 0.03}))
    out, ctx = look(make_ctx)
    assert out["status"] == "worse" and out["lead_now"] < 0 < out["lead_when_tested"]
    assert out["advice"].startswith("On new rows it is no better than always giving their average. It expected ")
    assert out["advice"].endswith("Train it again.") and "orders the rows" not in out["advice"]
    assert out["auc_now"] < 0.45
    assert next(c for c in ctx.checks if c["check"] == "still does well on new rows")["passed"] is False
    # Trained again on the new world, the challenger is better on rows that neither has seen.
    add(catalog, rows(140, 40, risk={"careful": 0.6, "usual": 0.2, "reckless": 0.03}, seed=3))
    train(make_ctx(asked(where="approved_on >= '2010-04-11'")))
    out, _ = look(make_ctx)
    assert out["challenger_version"] == 2 and out["challenger_error"] < out["compared_error"]
    assert out["status"] == "worse" and out["advice"].endswith("promote it.")


def test_a_general_rise_is_told_from_a_wrong_order(make_ctx, catalog, model):
    add(catalog, rows(100, 40, risk={"careful": 0.11, "usual": 0.5, "reckless": 0.86}))
    out, _ = look(make_ctx)
    assert out["status"] == "worse" and out["average_happened"] > out["average_expected"] + 0.1
    assert "It still orders the rows as well as before" in out["advice"]


def test_moved_inputs_are_seen_before_any_answer(make_ctx, catalog, model):
    add(catalog, rows(100, 40, scale=20, answered=False))
    out, ctx = look(make_ctx)
    assert out["status"] == "inputs moved" and out["columns_moved"] == ["amount_usd"] and out["lead_now"] is None
    assert "Their answers are not known yet" in out["advice"] and out["rows_with_answer"] == 0
    assert next(c for c in ctx.checks if c["check"] == "inputs have not moved")["observed"] == "amount_usd"


def test_it_needs_a_model_and_its_columns(make_ctx, catalog, model):
    with pytest.raises(ValueError, match="model_name must match"):
        check_model.resolve_params({"model_name": "No!"})
    with catalog.load_table("gld_test.paid").update_schema() as change:
        change.delete_column("lender")
    add(catalog, rows(100, 1).drop_columns(["lender"]))
    with pytest.raises(ValueError, match="no longer has the columns.*lender"):
        look(make_ctx)


def test_how_far_a_column_moved():
    rng = np.random.default_rng(1)
    a, b = pd.Series(rng.normal(size=5000)), pd.Series(rng.normal(size=5000))
    assert moved_by(a, b, False) < 0.02 and moved_by(a, b + 1, False) > 0.5
    assert moved_by(a, b.where(b > 0), False) > 1  # half of the values are empty now
    constant = pd.Series(np.zeros(500))
    assert moved_by(constant, constant, False) == 0 and moved_by(constant, constant + 1, False) > 1
    nothing = pd.Series(np.full(500, np.nan))
    assert moved_by(nothing, nothing, False) == 0
    words = pd.Series(["a", "b", None, "a"] * 100, dtype=object)
    assert moved_by(words, words, True) == 0
    assert moved_by(words, pd.Series(["new"] * 400, dtype=object), True) > 1


def test_periods_of_every_kind():
    days = pd.Series([dt.date(2024, 1, 1), dt.date(2024, 1, 3)])
    assert after(days, "2024-01-01").tolist() == [False, True]
    assert after(days, "2024-01-03", inclusive=True).tolist() == [False, True]
    stamps = pd.Series(pd.to_datetime(["2024-01-01T10:00Z", "2024-01-01T12:00Z"]))
    assert after(stamps, "2024-01-01 11:00:00+00:00").tolist() == [False, True]
    assert after(pd.Series([2023, 2024]), "2023").tolist() == [False, True]
    assert after(pd.Series(["0009", "0010"]), "0009").tolist() == [False, True]


def test_the_lead_over_the_average():
    y = np.array([0.0, 1.0] * 50)
    assert lead(y, np.full(100, 0.5), "classification")[1] == pytest.approx(0) and lead(y, y, "classification")[
        1
    ] == pytest.approx(1)
    assert lead(y, np.full(100, 0.5), "regression") == (0.5, 0) and lead(y, y, "regression") == (0, 1)


def test_a_better_challenger_and_a_tie():
    found = {"new_rows": 500, "lead_now": 0.2, "lead_when_tested": 0.2, "challenger_version": 3, "compared_rows": 400}
    said = verdict({**found, "compared_error": 1.0, "challenger_error": 0.9}, [])
    assert said == ("challenger better", "Version 3 does better on the same 400 rows. Look at it and promote it.")
    assert verdict({**found, "compared_error": 1.0, "challenger_error": 0.995}, [])[0] == "fine"


def test_how_much_worse_is_said():
    found = {
        "new_rows": 500,
        "lead_now": 0.1,
        "lead_when_tested": 0.5,
        "average_expected": 3.0,
        "average_happened": 4.0,
    }
    status, advice = verdict(found, ["a"])
    assert status == "worse" and "avoids 10% of the error of always giving their average, 50% when tested." in advice
    assert "It expected 3 on average, and 4 came." in advice
    # Small as the lead was, it is gone.
    assert verdict({**found, "lead_when_tested": 0.0, "lead_now": -0.1}, [])[0] == "worse"
