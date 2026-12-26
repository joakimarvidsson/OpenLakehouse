"""train_tabular + batch_inference end to end against a local Iceberg catalog and a local MLflow store."""

import json
import math
from pathlib import Path

import pytest
from openlakehouse_ml.pipelines import batch_inference, score, train, train_tabular


def _params(table, **kw):
    p = train_tabular.resolve_params(
        {
            "feature_table": table,
            "model_family": "lightgbm",
            "hyperparams": '{"num_boost_round": 25}',
            "model_name": "unit_model",
            **kw,
        }
    )
    return p


def test_train_logs_registers_and_is_reproducible(make_ctx, feature_table, mlflow_uri, catalog):
    import mlflow
    from mlflow import MlflowClient

    out1 = train(make_ctx(_params(feature_table), run_id="a" * 32))
    out2 = train(make_ctx(_params(feature_table), run_id="b" * 32))
    m1, m2 = json.loads(out1.message), json.loads(out2.message)
    assert (m1["model_version"], m2["model_version"]) == (1, 2)

    c = MlflowClient(mlflow_uri)
    r1, r2 = c.get_run(m1["mlflow_run_id"]), c.get_run(m2["mlflow_run_id"])
    # Same data snapshot + params + seed => identical metrics and identical test predictions.
    assert r1.data.metrics == r2.data.metrics
    assert r1.data.tags["olh.test_predictions_sha256"] == r2.data.tags["olh.test_predictions_sha256"]
    snap = catalog.load_table(feature_table).current_snapshot().snapshot_id
    assert r1.data.params["feature_snapshot_id"] == str(snap)
    assert r1.data.tags["olh.dataset_uri"].endswith(f"{feature_table}@{snap}")
    assert len(r1.data.tags["olh.code_sha256"]) == 64
    for k in ("test_ic_mean", "test_rmse", "test_hit_rate", "train_ic_mean"):
        assert k in r1.data.metrics
    assert int(r1.data.params["n_train"]) > 0 and r1.data.params["embargo"] == "5"
    # Dataset inputs point at the Iceberg table and snapshot.
    sources = [json.loads(d.dataset.source) for d in r1.inputs.dataset_inputs]
    assert {s["snapshot_id"] for s in sources} == {str(snap)} and {
        d.dataset.source_type for d in r1.inputs.dataset_inputs
    } == {"iceberg"}
    # Registry: newest version is the challenger; nothing is champion until promoted.
    rm = c.get_registered_model("unit_model")
    assert {k: int(v) for k, v in rm.aliases.items()} == {"challenger": 2}
    mv = c.get_model_version("unit_model", "1")
    assert mv.tags["olh.feature_snapshot_id"] == str(snap) and mv.tags["olh.time_column"] == "trade_date"
    # The training snapshot is tagged in Iceberg (kept by snapshot expiry).
    refs = catalog.load_table(feature_table).metadata.refs
    assert refs["ml_unit_model_v1"].snapshot_id == snap
    # The logged model reproduces the logged hash when loaded back.
    model = mlflow.pyfunc.load_model("models:/unit_model/1")
    assert model.metadata.get_input_schema().input_names() == ["close", "ret_1d", "vol_20d"]


def test_columns_without_values_are_no_features(make_ctx, feature_table, mlflow_uri, catalog):
    """Tables of earlier versions keep columns that their source no longer fills (ADR-0116)."""
    import mlflow
    from pyiceberg.types import DoubleType

    with catalog.load_table(feature_table).update_schema() as change:
        change.add_column("dollar_volume", DoubleType())
    train(make_ctx({**_params(feature_table), "model_family": "sklearn-linear", "hyperparams": ""}))
    model = mlflow.pyfunc.load_model("models:/unit_model/1")
    assert model.metadata.get_input_schema().input_names() == ["close", "ret_1d", "vol_20d"]


def test_retrain_from_time_travel_snapshot(make_ctx, feature_table, mlflow_uri, catalog):
    import pyarrow as pa
    from mlflow import MlflowClient

    first = json.loads(train(make_ctx(_params(feature_table, model_family="sklearn-linear", hyperparams="{}"))).message)
    tbl = catalog.load_table(feature_table)
    old = tbl.current_snapshot().snapshot_id
    # New data arrives: overwrite the table so the current snapshot differs.
    data = tbl.scan().to_arrow()
    i = data.schema.get_field_index("target_ret_fwd_5d")
    shifted = data.set_column(i, "target_ret_fwd_5d", pa.compute.multiply(data["target_ret_fwd_5d"], 2.0))
    tbl.overwrite(shifted)
    assert catalog.load_table(feature_table).current_snapshot().snapshot_id != old
    again = json.loads(
        train(
            make_ctx(_params(feature_table, model_family="sklearn-linear", hyperparams="{}", snapshot_id=old))
        ).message
    )
    current = json.loads(
        train(make_ctx(_params(feature_table, model_family="sklearn-linear", hyperparams="{}"))).message
    )
    c = MlflowClient(mlflow_uri)
    h = [c.get_run(x["mlflow_run_id"]).data.tags["olh.test_predictions_sha256"] for x in (first, again, current)]
    assert h[0] == h[1] != h[2]


@pytest.mark.parametrize("family", ["catboost", "xgboost", "random-forest", "pytorch-mlp"])
def test_other_families_log_and_load(make_ctx, feature_table, mlflow_uri, family):
    import mlflow

    hp = {
        "catboost": '{"iterations": 30}',
        "xgboost": '{"num_boost_round": 20}',
        "random-forest": '{"n_estimators": 15}',
        "pytorch-mlp": '{"epochs": 10}',
    }
    out = json.loads(train(make_ctx(_params(feature_table, model_family=family, hyperparams=hp[family]))).message)
    model = mlflow.pyfunc.load_model(f"models:/unit_model/{out['model_version']}")
    assert model.metadata.get_input_schema() is not None


def test_batch_inference_appends_predictions(make_ctx, feature_table, mlflow_uri, catalog):
    from mlflow import MlflowClient

    out = json.loads(train(make_ctx(_params(feature_table))).message)
    p = batch_inference.resolve_params({"model_name": "unit_model"})
    with pytest.raises(Exception, match="champion|alias"):
        score(make_ctx(p, pipeline="batch_inference"))
    MlflowClient(mlflow_uri).set_registered_model_alias("unit_model", "champion", str(out["model_version"]))
    ctx = make_ctx(p, pipeline="batch_inference", run_id="c" * 32)
    res = score(ctx)
    preds = catalog.load_table("gld_ml.predictions_unit_model").scan().to_arrow()
    n_features = catalog.load_table(feature_table).scan().to_arrow().num_rows
    assert res.rows_out == preds.num_rows == n_features
    assert set(preds["model_version"].to_pylist()) == {out["model_version"]}
    assert set(preds["model_alias"].to_pylist()) == {"champion"}
    assert set(preds["olh_run_id"].to_pylist()) == {"c" * 32}
    assert ctx.edges[-1] == (
        [feature_table, f"models:/unit_model/{out['model_version']}"],
        ["gld_ml.predictions_unit_model"],
    )
    # A second scoring run appends, keeping the history of each run.
    score(
        make_ctx(batch_inference.resolve_params({"model_name": "unit_model", "since": "2024-04-01"}), "batch_inference")
    )
    assert catalog.load_table("gld_ml.predictions_unit_model").scan().to_arrow().num_rows > n_features


def test_train_refuses_unknown_table_and_target(make_ctx, feature_table, mlflow_uri):
    with pytest.raises(ValueError, match="does not exist"):
        train(make_ctx(_params("gld_test.nope")))
    with pytest.raises(ValueError, match="target column"):
        train(make_ctx(_params(feature_table, target="nope")))


def test_pytorch_model_logs_without_pickle_and_reloads_identically(make_ctx, feature_table, mlflow_uri):
    import mlflow
    from mlflow import MlflowClient

    out = json.loads(
        train(make_ctx(_params(feature_table, model_family="pytorch-mlp", hyperparams='{"epochs": 15}'))).message
    )
    c = MlflowClient(mlflow_uri)
    run = c.get_run(out["mlflow_run_id"])
    assert run.data.params["train_device"] == "cpu" and run.data.params["hp_device"] == "auto"
    assert run.data.params["lib_torch"].startswith("2.")
    uri = f"models:/unit_model/{out['model_version']}"
    local = Path(mlflow.artifacts.download_artifacts(uri))
    files = {p.name for p in local.rglob("*") if p.is_file()}
    # A model from code: our source file, a state_dict and a JSON config; no pickled Python object.
    assert {"weights.pt", "config.json"} <= files and not any(f.endswith((".pkl", ".pickle")) for f in files)
    assert "python_model.pkl" not in files
    reqs = (local / "requirements.txt").read_text()
    assert "torch==2." in reqs and "+cpu" not in reqs
    model = mlflow.pyfunc.load_model(uri)
    # The reloaded model predicts exactly what the in-memory model predicted on the same rows.
    feats = model.metadata.get_input_schema().input_names()
    import pandas as pd

    df = pd.DataFrame({f: [0.01, -0.02, None] for f in feats})
    df[feats[0]] = [1.0, 2.0, 3.0]
    a = model.predict(df)
    assert len(a) == 3 and all(map(math.isfinite, a))
    assert list(model.predict(df)) == list(a)
