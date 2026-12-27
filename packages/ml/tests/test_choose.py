"""The comparison of model families on the training rows (ADR-0178)."""

import json

import pytest
from openlakehouse_ml import choose as module
from openlakehouse_ml.pipelines import train, train_tabular
from test_tabular import loans, params  # noqa: F401 — a fixture

FEW = ("sklearn-linear", "lightgbm")


@pytest.fixture(autouse=True)
def no_download(monkeypatch):
    def weights(task):
        raise ValueError("The weights of TabICL could not be fetched")

    monkeypatch.setattr("openlakehouse_ml.foundation.weights", weights)


def run(ctx):
    return json.loads(train(ctx).message)


def best(table, **kw):
    return params(table, **{"model_family": "best", "hyperparams": "{}", **kw})


def test_the_best_on_later_training_rows_is_trained(make_ctx, loans, mlflow_uri):  # noqa: F811
    from mlflow import MlflowClient

    ctx = make_ctx(best(loans))
    out = run(ctx)
    scores = out["compared"]
    ranked = [f for f in scores if f != "average"]
    assert out["model_family"] == ranked[0] and list(scores.values()) == sorted(scores.values())
    assert set(ranked) == set(module.FAMILIES) - {"tabicl"}  # which could not be fetched, and that is said
    assert any("tabicl is left out: The weights" in text for _, text in ctx.logs)
    assert scores[ranked[0]] < scores["average"] and out["test_auc"] > 0.72
    client = MlflowClient(mlflow_uri)
    told = client.get_model_version("will_it_fail", str(out["model_version"])).tags
    assert told["olh.model_family"] == ranked[0]
    assert json.loads(told["olh.compared"]) == {"measure": "log_loss", "scores": scores}
    settings = client.get_run(out["mlflow_run_id"]).data.params
    assert settings["model_family"] == ranked[0]
    # The model is the one that its family gives when it is asked for by name.
    named = run(make_ctx(best(loans, model_family=ranked[0])))
    assert named["test_auc"] == out["test_auc"] and "compared" not in named


def test_the_test_rows_have_no_say(make_ctx, loans, mlflow_uri, monkeypatch):  # noqa: F811
    monkeypatch.setattr(module, "FAMILIES", FEW)
    seen = []
    inner = module.time_split
    monkeypatch.setattr(module, "time_split", lambda df, *a: seen.append(df) or inner(df, *a))
    ctx = make_ctx(best(loans, embargo=3))
    run(ctx)
    split = next(text for _, text in ctx.logs if text.startswith("Time split"))
    assert f"'train_end': '{seen[0]['approved_on'].max()}'" in split and f"'n_train': {len(seen[0])}" in split


def test_numbers_are_compared_by_their_error_and_a_useless_model_is_named(
    make_ctx,
    loans,  # noqa: F811
    mlflow_uri,
    monkeypatch,
):
    monkeypatch.setattr(module, "FAMILIES", FEW)
    ctx = make_ctx(best(loans, target="amount_usd", features="is_credit_line"))
    out = run(ctx)
    assert set(out["compared"]) == {*FEW, "average"} and out["compared"]["average"] > 1000
    check = next(c for c in ctx.checks if c["check"] == "a model is better than always the average")
    assert check["passed"] == (out["compared"][out["model_family"]] < out["compared"]["average"])


def test_what_it_needs(make_ctx, loans, mlflow_uri):  # noqa: F811
    with pytest.raises(ValueError, match="hyperparams belong to one family"):
        train_tabular.resolve_params({**best(loans), "hyperparams": '{"num_leaves": 7}'})
    with pytest.raises(ValueError, match="at least two periods"):
        train(make_ctx(best(loans, embargo=0, test_fraction=0.98, where="approved_on < '2010-03-01'")))


def test_few_periods_shorten_the_gap(make_ctx, loans, mlflow_uri, monkeypatch):  # noqa: F811
    monkeypatch.setattr(module, "FAMILIES", FEW)
    ctx = make_ctx(best(loans, embargo=5, where="approved_on < '2010-01-11'"))
    run(ctx)
    assert any("Only 3 periods to compare on, so 1 instead of 5" in text for _, text in ctx.logs)
