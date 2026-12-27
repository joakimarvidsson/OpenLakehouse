"""Models that choose one of several labels (ADR-0183)."""

import datetime as dt
import json

import numpy as np
import pandas as pd
import pyarrow as pa
import pytest
from openlakehouse.pipelines.base import DataQualityError
from openlakehouse_ml import choose
from openlakehouse_ml.metrics import always, by_label, category_metrics
from openlakehouse_ml.monitoring import check, check_model
from openlakehouse_ml.pipelines import batch_inference, score, train, train_tabular
from openlakehouse_ml.serving import ModelServer
from openlakehouse_ml.tabular import OTHER, as_label, labels_of
from test_tabular import FAST

KIND = {"night": (0.7, 0.2, 0.1), "day": (0.1, 0.6, 0.3), "dawn": (0.2, 0.2, 0.6)}
LABELS = ("off road", "other car", "pedestrian")


def crashes(first_day=0, days=200, kind=KIND, seed=1):
    """Crashes whose kind depends on the light and, for pedestrians, on the speed. A few have a rare kind."""
    rng = np.random.default_rng(seed)
    n = days * 20
    light = rng.choice(list(kind), n)
    speed = rng.integers(20, 80, n).astype("float64")
    names = [str(rng.choice(LABELS, p=kind[x])) for x in light]
    names = ["pedestrian" if s < 28 else k for k, s in zip(names, speed, strict=True)]
    names = [None if i % 101 == 0 else "animal" if i % 97 == 0 else k for i, k in enumerate(names)]
    start = dt.date(2020, 1, 1) + dt.timedelta(days=first_day)
    return pa.table(
        {
            "crash_id": [f"C{first_day:05d}-{i:05d}" for i in range(n)],
            "day": [start + dt.timedelta(days=i // 20) for i in range(n)],
            "light": light.tolist(),
            "speed": speed,
            "is_wet": [bool(x) for x in rng.integers(0, 2, n)],
            "kind": names,
            "kind_code": pa.array([None if k is None else sum(map(ord, k)) % 7 for k in names], pa.int64()),
            "told_after": [None if k is None else f"report on {k}" for k in names],
        }
    )


@pytest.fixture
def table(catalog):
    data = crashes()
    catalog.create_namespace("gld_test")
    catalog.create_table("gld_test.crashes", schema=data.schema).append(data)
    return "gld_test.crashes"


def params(family="lightgbm", **kw):
    return train_tabular.resolve_params(
        {
            "feature_table": "gld_test.crashes",
            "target": "kind",
            "time_column": "day",
            "entity_column": "crash_id",
            "features": "light,speed,is_wet",
            "model_family": family,
            "hyperparams": FAST.get(family, "{}"),
            "model_name": "kind_of_crash",
            **kw,
        }
    )


@pytest.mark.parametrize("family", FAST)
def test_every_family_chooses_a_label(make_ctx, table, mlflow_uri, catalog, family):
    from mlflow import MlflowClient

    ctx = make_ctx(params(family))
    out = json.loads(train(ctx).message)
    assert out["test_accuracy"] > out["test_most_common"] + 0.1 and out["test_top2_accuracy"] > out["test_accuracy"]
    assert "gives_answer_away" not in out and set(out["main_columns"]) <= {"light", "speed", "is_wet"}
    client = MlflowClient(mlflow_uri)
    run = client.get_run(out["mlflow_run_id"]).data
    assert run.params["task"] == "categories" and run.metrics["test_log_loss"] < run.metrics["test_base_log_loss"]
    labels = json.loads(client.get_model_version("kind_of_crash", "1").tags["olh.labels"])
    assert set(labels) == {*LABELS, "animal"}  # 41 rows of it in all, enough to be learned
    # Scored into a table, and online, with the same answer.
    client.set_registered_model_alias("kind_of_crash", "champion", "1")
    asked = batch_inference.resolve_params({"model_name": "kind_of_crash", "since": "2020-07-01"})
    n = score(make_ctx(asked, "batch_inference")).rows_out
    rows = catalog.load_table("gld_ml.predictions_kind_of_crash").scan().to_arrow().to_pandas()
    assert len(rows) == n and set(rows["prediction"]) <= set(labels)
    first = rows.iloc[0]
    chances = json.loads(first["probabilities"])
    assert set(chances) == set(labels) and sum(chances.values()) == pytest.approx(1, abs=1e-5)
    assert max(chances, key=chances.get) == first["prediction"]
    data = catalog.load_table(table).scan().to_pandas().set_index("crash_id").loc[first["crash_id"]]
    case = {"light": data["light"], "speed": float(data["speed"]), "is_wet": float(data["is_wet"])}
    online = ModelServer(mlflow_uri).predict("kind_of_crash", instances=[case, {**case, "light": "eclipse"}])
    assert online["task"] == "categories" and online["predictions"][0]["prediction"] == first["prediction"]
    assert online["predictions"][0]["probability"] == pytest.approx(first["probability"], abs=1e-6)
    assert sum(online["predictions"][1]["probabilities"].values()) == pytest.approx(1)


def test_a_slow_night_is_told_from_a_fast_one(make_ctx, table, mlflow_uri):
    from mlflow import MlflowClient

    ctx = make_ctx(params())
    out = json.loads(train(ctx).message)
    MlflowClient(mlflow_uri).set_registered_model_alias("kind_of_crash", "champion", "1")
    night = {"light": "night", "speed": 60.0, "is_wet": 0.0}
    asked = [night, {**night, "speed": 22.0}, {**night, "light": "dawn"}]
    said = ModelServer(mlflow_uri).predict("kind_of_crash", instances=asked)["predictions"]
    assert [p["prediction"] for p in said] == ["off road", "pedestrian", "pedestrian"]
    assert any(text.startswith("off road: ") and "test rows found" in text for _, text in ctx.logs)
    assert json.loads(train(make_ctx(params())).message)["test_accuracy"] == out["test_accuracy"]


def test_a_column_that_tells_the_label_is_named(make_ctx, table, mlflow_uri):
    out = json.loads(train(make_ctx(params(features="light,speed,told_after"))).message)
    assert out["test_accuracy"] > 0.98 and out["gives_answer_away"] == "told_after"


def test_codes_are_labels_when_asked(make_ctx, table, mlflow_uri):
    out = json.loads(train(make_ctx(params(target="kind_code", task="categories"))).message)
    assert out["test_accuracy"] > out["test_most_common"]
    assert "test_rmse" in json.loads(train(make_ctx(params(target="kind_code"))).message)
    with pytest.raises(ValueError, match="task is categories"):
        train(make_ctx(params(task="regression")))


def test_the_best_family_is_picked(make_ctx, table, mlflow_uri, monkeypatch):
    monkeypatch.setattr(choose, "FAMILIES", ("sklearn-linear", "lightgbm"))
    out = json.loads(train(make_ctx(params("best", hyperparams="{}"))).message)
    scores = out["compared"]
    assert set(scores) == {"sklearn-linear", "lightgbm", "average"}
    assert out["model_family"] == next(iter(scores)) and list(scores)[-1] == "average"


def test_it_is_checked_on_newer_rows(make_ctx, table, mlflow_uri, catalog):
    from mlflow import MlflowClient

    train(make_ctx(params()))
    client = MlflowClient(mlflow_uri)
    client.set_registered_model_alias("kind_of_crash", "champion", "1")

    def look():
        asked = check_model.resolve_params({"model_name": "kind_of_crash"})
        return json.loads(check(make_ctx(asked, "check_model")).message)

    catalog.load_table(table).append(crashes(200, 20, seed=2))
    out = look()
    assert out["status"] == "fine" and out["measure"] == "log_loss" and out["lead_now"] > 0.1
    assert "average_expected" not in out and out["auc_now"] is None
    # A second model with the same labels is compared on the same rows.
    turned = {"night": KIND["dawn"], "day": KIND["night"], "dawn": KIND["day"]}
    catalog.load_table(table).append(crashes(220, 60, turned, seed=3))
    out = look()
    assert out["status"] == "worse" and "Train it again" in out["advice"]
    train(make_ctx(params(embargo=0, test_fraction=0.02)))
    assert look()["challenger_version"] == 2


def test_rare_labels_are_put_together_and_text_is_no_label(make_ctx, table, catalog, mlflow_uri):
    y = pd.Series(["a"] * 50 + ["b"] * 30 + ["c"] * 15 + ["d"] * 10)
    assert labels_of(y) == ["a", "b", OTHER]
    assert as_label(pd.Series(["b", "c", "new"]), ["a", "b", OTHER]).tolist() == ["b", OTHER, OTHER]
    few = pd.Series(["a"] * 50 + ["b"] * 30 + ["c"] * 5)
    assert labels_of(few) == ["a", "b"]
    assert as_label(pd.Series(["b", "c"]), ["a", "b"]).isna().tolist() == [False, True]
    many = pd.Series([f"k{i % 30:02d}" for i in range(900)])
    assert len(labels_of(many)) == 20 and labels_of(many)[-1] == OTHER
    with pytest.raises(DataQualityError, match="group them in a SQL model"):
        train(make_ctx(params(target="crash_id", entity_column="kind", features="speed")))


def test_the_figures():
    chances = pd.DataFrame({"a": [0.7, 0.2, 0.6, 0.1], "b": [0.2, 0.7, 0.3, 0.3], "c": [0.1, 0.1, 0.1, 0.6]})
    y = np.array(["a", "b", "b", "c"], dtype=object)
    shares = {"b": 0.5, "a": 0.25, "c": 0.25}
    m = category_metrics(y, chances, shares)
    assert (m["accuracy"], m["most_common"], m["top2_accuracy"]) == (0.75, 0.5, 1.0)
    assert m["mean_recall"] == pytest.approx((1 + 0.5 + 1) / 3)
    assert m["log_loss"] == pytest.approx(-np.mean(np.log([0.7, 0.7, 0.3, 0.6])))
    assert category_metrics(y, always(shares, 4), shares)["log_loss"] == m["base_log_loss"]
    assert by_label(y, chances)["b"] == {"rows": 2, "found": 0.5, "right": 1.0}
    assert by_label(y, chances)["a"] == {"rows": 1, "found": 1.0, "right": 0.5}
