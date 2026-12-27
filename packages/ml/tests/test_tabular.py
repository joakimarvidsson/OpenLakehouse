"""Yes/no models, text columns, the row filter and the warning about columns that give the answer away (ADR-0173)."""

import datetime as dt
import json

import numpy as np
import pandas as pd
import pyarrow as pa
import pytest
from openlakehouse_ml.metrics import yes_no_metrics
from openlakehouse_ml.models import FAMILIES
from openlakehouse_ml.pipelines import batch_inference, score, train, train_tabular
from openlakehouse_ml.serving import ModelServer, ServingError
from openlakehouse_ml.tabular import fit_tabular, gives_answer_away

FAST = {
    "sklearn-linear": "{}",
    "random-forest": '{"n_estimators": 15}',
    "lightgbm": '{"num_boost_round": 30}',
    "xgboost": '{"num_boost_round": 30}',
    "catboost": '{"iterations": 30}',
    "pytorch-mlp": '{"epochs": 5}',
}


@pytest.fixture
def loans(catalog):
    """Loans in the shape of gld_loans.fct_loan: failing depends on the lender and the size, and months is overwritten
    for those that failed."""
    rng = np.random.default_rng(3)
    n = 4000
    lender = rng.choice(["careful", "usual", "reckless"], n)
    amount = rng.lognormal(11, 1, n)
    risk = pd.Series(lender).map({"careful": 0.03, "usual": 0.2, "reckless": 0.6}).to_numpy() * (
        1.3 - 0.6 * (amount > 60_000)
    )
    failed = rng.random(n) < risk
    day = dt.date(2010, 1, 1)
    table = pa.table(
        {
            "loan_id": pa.array([f"L{i:05d}" for i in range(n)]),
            "approved_on": pa.array([day + dt.timedelta(days=int(i // 10)) for i in range(n)]),
            "program": pa.array(["504" if i % 5 == 0 else "7a" for i in range(n)]),
            "lender": pa.array([None if i % 50 == 0 else str(x) for i, x in enumerate(lender)]),
            "amount_usd": pa.array(amount),
            "is_credit_line": pa.array([None if i % 7 == 0 else bool(i % 2) for i in range(n)]),
            "months": pa.array(np.where(failed, rng.integers(5, 40, n), 120).astype("int64")),
            "is_failed": pa.array([None if i % 97 == 0 else bool(x) for i, x in enumerate(failed)]),
            "failed_01": pa.array(failed.astype("int64")),
        }
    )
    catalog.create_namespace("gld_test")
    catalog.create_table("gld_test.loans", schema=table.schema).append(table)
    return "gld_test.loans"


def params(table, family="lightgbm", **kw):
    return train_tabular.resolve_params(
        {
            "feature_table": table,
            "target": "is_failed",
            "time_column": "approved_on",
            "entity_column": "loan_id",
            "features": "lender,amount_usd,is_credit_line",
            "model_family": family,
            "hyperparams": FAST[family],
            "model_name": "will_it_fail",
            **kw,
        }
    )


@pytest.mark.parametrize("family", FAMILIES)
def test_every_family_answers_yes_or_no_from_text_and_numbers(make_ctx, loans, mlflow_uri, catalog, family):
    from mlflow import MlflowClient

    ctx = make_ctx(params(loans, family, where="program = '7a'"))
    out = json.loads(train(ctx).message)
    assert out["test_auc"] > 0.72 and out["test_top10_capture"] > 0.15 and "test_rmse" not in out
    assert next(iter(out["main_columns"])) == "lender" and "gives_answer_away" not in out
    client = MlflowClient(mlflow_uri)
    run = client.get_run(out["mlflow_run_id"]).data
    assert run.params["task"] == "classification" and run.params["where"] == "program = '7a'"
    # The probabilities are on the scale of what happened.
    assert abs(run.metrics["test_mean_prediction"] - run.metrics["test_base_rate"]) < 0.06
    # The model that is stored scores the table as it did in training, rows without a lender included.
    client.set_registered_model_alias("will_it_fail", "champion", "1")
    asked = batch_inference.resolve_params({"model_name": "will_it_fail", "where": "program = '504'"})
    assert score(make_ctx(asked, "batch_inference")).rows_out == 800
    rows = catalog.load_table("gld_ml.predictions_will_it_fail").scan().to_arrow().to_pandas()
    assert rows["prediction"].between(0, 1).all()
    # Online predictions equal the ones of the table.
    data = catalog.load_table(loans).scan().to_pandas().set_index("loan_id")
    ids = ["L00000", "L00005", "L00010"]
    features = ["lender", "amount_usd", "is_credit_line"]
    asked = [{f: _plain(data.loc[i, f]) for f in features} for i in ids]
    server = ModelServer(mlflow_uri)
    online = server.predict("will_it_fail", instances=asked)
    assert online["task"] == "classification" and asked[0]["lender"] is None
    stored = rows.set_index("loan_id").loc[ids, "prediction"].tolist()
    assert [p["prediction"] for p in online["predictions"]] == pytest.approx(stored, abs=1e-7)
    new_lender = {**asked[1], "lender": "opened yesterday"}
    assert 0 < server.predict("will_it_fail", instances=[new_lender])["predictions"][0]["prediction"] < 1
    with pytest.raises(ServingError, match="lender must be text"):
        server.predict("will_it_fail", instances=[{**asked[1], "lender": 5}])


def _plain(value):
    if value is None or (isinstance(value, float) and np.isnan(value)):
        return None
    return value if isinstance(value, str) else float(value)


def test_the_same_run_twice_gives_the_same_model(make_ctx, loans, mlflow_uri):
    from mlflow import MlflowClient

    runs = [json.loads(train(make_ctx(params(loans))).message)["mlflow_run_id"] for _ in range(2)]
    a, b = (MlflowClient(mlflow_uri).get_run(r).data for r in runs)
    assert a.metrics == b.metrics
    assert a.tags["olh.test_predictions_sha256"] == b.tags["olh.test_predictions_sha256"]


def test_a_column_that_gives_the_answer_away_is_named(make_ctx, loans, mlflow_uri):
    ctx = make_ctx(params(loans, features="lender,amount_usd,months"))
    out = json.loads(train(ctx).message)
    assert out["test_auc"] > 0.95 and out["gives_answer_away"] == "months"
    check = next(c for c in ctx.checks if c["check"] == "no single column gives the answer away")
    assert check["passed"] is False and check["observed"].startswith("months: ")
    assert any(level == "WARN" and "because of months" in text for level, text in ctx.logs)
    assert gives_answer_away(0.8, {"months": 0.9}) is None and gives_answer_away(0.95, {"a": 0.3, "b": 0.3}) is None


def test_a_number_from_text(make_ctx, loans, mlflow_uri):
    out = json.loads(train(make_ctx(params(loans, target="amount_usd", features="lender,months"))).message)
    assert out["test_rmse"] > 0 and "test_auc" not in out and set(out["main_columns"]) <= {"lender", "months"}


def test_zero_and_one_are_yes_and_no_when_asked(make_ctx, loans, mlflow_uri):
    asked = params(loans, target="failed_01", features="lender", task="classification")
    assert json.loads(train(make_ctx(asked)).message)["test_auc"] > 0.7
    assert "test_rmse" in json.loads(train(make_ctx({**asked, "task": "auto"})).message)
    with pytest.raises(ValueError, match="other than 0 and 1"):
        train(make_ctx({**asked, "target": "months"}))
    with pytest.raises(ValueError, match="is text"):
        train(make_ctx({**asked, "target": "program"}))


def test_one_answer_only_is_refused(make_ctx, loans, mlflow_uri):
    with pytest.raises(Exception, match="only one answer"):
        train(make_ctx(params(loans, where="failed_01 = 0", features="lender")))


def test_the_row_filter_is_checked(make_ctx, loans, mlflow_uri):
    for bad in ("program = '7a'; drop table x", "select 1", "is_failed", "x" * 2001):
        with pytest.raises(ValueError, match="where"):
            params(loans, where=bad)
        with pytest.raises(ValueError, match="where"):
            batch_inference.resolve_params({"model_name": "will_it_fail", "where": bad})
    for bad in ("no_such_column = 1", "approved_on > 'yesterday'"):
        with pytest.raises(ValueError, match="where does not fit"):
            train(make_ctx(params(loans, where=bad)))


def test_the_answer_of_a_row_is_not_in_its_own_input():
    """Every value occurs once: with its own answer in the average, the text would tell everything."""
    n = 2000
    rng = np.random.default_rng(0)
    X = pd.DataFrame({"id": [f"v{i}" for i in range(n)], "size": rng.normal(size=n)})
    y = (rng.random(n) < 0.3).astype("float64")
    from openlakehouse_ml.models import DEFAULTS

    model, _ = fit_tabular("lightgbm", X, y, {"id"}, DEFAULTS["lightgbm"], 1, "classification")
    unseen = X.assign(id="another")
    spread = np.ptp(model.predict(None, unseen[unseen["size"].abs() < 0.01]))
    assert spread < 0.2 and abs(model.predict(None, unseen).mean() - y.mean()) < 0.05


def test_yes_no_metrics():
    y = np.array([0, 0, 0, 0, 0, 0, 0, 1, 0, 1])
    m = yes_no_metrics(y, np.linspace(0, 0.9, 10), "test_")
    assert m["test_auc"] == pytest.approx(15 / 16) and m["test_base_rate"] == 0.2
    assert m["test_top10_capture"] == 0.5 and m["test_mean_prediction"] == pytest.approx(0.45)
